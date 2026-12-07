# Data Pipeline

The data pipeline for Boston Resilience Twin. It turns Boston's 311 requests, weather, tides and NWS alerts into the tables the models train on: storm-related requests per neighborhood, day and storm group from 2015 to today, a surge label for each neighborhood and day, and a feature table that uses only what was known by 6 PM the evening before (#16).

Everything here runs two ways: script by script on your own machine, or as one Airflow DAG (`daily_pipeline`) in Docker. Both download into `Data-Pipeline/data/raw/` and write the same files.

Contents:

1. [What the pipeline does](#what-the-pipeline-does)
2. [Environment setup](#environment-setup)
3. [Get the raw data](#get-the-raw-data)
4. [Run it step by step](#run-it-step-by-step)
5. [Run it in Airflow](#run-it-in-airflow)
   - [The evening run on airflow-vm (D8)](#the-evening-run-on-airflow-vm-d8)
6. [Small run: one year](#small-run-one-year)
7. [Evening forecast inputs](#evening-forecast-inputs)
8. [Code structure](#code-structure)
9. [DVC and reproducibility](#dvc-and-reproducibility)
10. [Bias detection and mitigation](#bias-detection-and-mitigation)
11. [Evaluation criteria](#evaluation-criteria)

Every command below, except in "Evening forecast inputs", which gives its own run dates, was run in a fresh clone on 2026-10-27 (macOS, Apple silicon, Docker Desktop with 8 GB). Times and row counts are from that run. The city adds new requests every day, so your counts will be a little higher. That run had no NOAA token or NWS user agent, so the three weather tasks that need them, and `feature_table`, which reads the NOAA download, were marked success instead of run ([Run it in Airflow](#run-it-in-airflow) shows how).

## What the pipeline does

```
ingest_legacy_311 -> ingest_new_311     ingest_static_layers     ingest_noaa_logan, ingest_tides,
  (Analyze Boston, 13 CSVs)               (tracts, neighborhoods,   ingest_open_meteo, ingest_alert_history,
          |                                population, flood zones)  ingest_nws_forecasts, ingest_nws_alerts
          |                                         |                          |
     validate_raw  <--------------------------------+--------------------------+
          |                                         |
  parse_legacy_311   parse_new_311                  |
  (one task a year)       |                         |
  merge_legacy_311        |                         |
          \             /                           |
           combine_311   (category map, switch dates)
                |                                   |
           spatial_join  <--------------------------+
                |
           daily_counts  ->  processed/daily_counts.parquet
            /       \
  surge_labels     feature_table   ->  processed/labels.parquet, features.parquet
            \       /
        validate_processed
            /       \
  schema_and_statistics   bias_slicing   ->  processed/stats/, interim/reports/bias/
            \       /
             push_data   (DVC)

  validate_processed   forecast_rows   ->  forecast/<as_of>/features.parquet
                  \     /
              write_manifest   ->  manifests/<as_of>.json
                 /         \
        score_forecast     write_history   ->  forecasts/<forecast_date>.parquet, forecasts/history.json (#239)
           /       \
   evening_summary   evening_brief   ->  Slack: the summary, and brt-agent's brief (#173)
```

`forecast_rows` follows `feature_table`. `write_manifest`, `score_forecast` and `evening_summary` publish the evening's forecast, only in the full build's evening run on airflow-vm, and only when that run started before midnight Boston (#162, ADR-041, ADR-048); everywhere else they skip. They wait for neither the push nor the two reports.

`evening_brief` (#173, ADR-044) asks the agent service `brt-agent` for the brief of tomorrow's forecast and posts it to Slack. It skips where the evening tasks above skip, and it starts only after the forecast is published, which it never changes. It keeps the evening's count of Gemini calls in `forecast/<as_of>/brief_calls.json`, within the cap in `config/evening_run.csv`. A brief that is not published fails the task, and its alert says why.

`write_history` (#239) counts the labels the manifest names into `forecasts/history.json`, which the map page's History tab reads (`history/v1`, [history-file.md](../docs/contracts/history-file.md)): each day's storm requests citywide, their usual level and the neighborhoods in surge, up to the manifest's `last_final_label_date`, and each neighborhood's surge days by year. It skips where the evening tasks above skip. Nothing waits for it, so a history that fails holds up neither the forecast, the summary nor the brief.

- **Two 311 systems.** The city is moving from the legacy system (yearly files since 2015) to a new one (one export, starting in 2025), category by category. `combine_311` maps both onto one set of categories with `docs/data/category-map.csv`, records each category's switch date in `docs/data/change-points.csv`, and drops legacy cases that were resubmitted in the new system. New-system times carry a `+00` suffix but are Boston local (ADR-020).
- **Placement.** `spatial_join` puts every request in a 2020 Census tract and its neighborhood by coordinates. The modeling unit is one of 24 tract-built neighborhoods (ADR-004). Requests with no coordinates, at the City Hall placeholder point, or outside Boston are kept and labeled, not dropped.
- **Counts.** `daily_counts` counts storm-related requests (snow and ice, flooding, trees) per neighborhood, day and storm group, fills days with no requests with 0, and adds the ADR-005 baseline counts. Legacy rows opened after their category's switch date are kept (ADR-021).
- **Downloads.** `ingest_311.py` keeps the 13 Analyze Boston files current on the schedule in `config/ingest_311_sources.csv` (2026 and the new system daily, 2025 weekly, older years monthly) and replaces a file only when its source changed. The weather, tide and alert tasks add to their history in `data/raw/weather/`, `data/raw/tides/`, `data/raw/open_meteo/` and `data/raw/nws_alerts/` (#7, #8, ADR-014).
- **Checks.** Great Expectations runs on the raw files before parsing and on the processed tables after. A failed check fails the run and names the check.
- **Labels and features.** `surge_labels` marks a neighborhood-day as a surge when its storm requests are well above the same weeks of the 3 years before (ADR-005; rules in `config/surge_rules.csv`). `feature_table` builds one row per neighborhood and day from 311 lags (raw and self-relative, #33), NWS alerts from the Iowa Environmental Mesonet archive (ADR-014), observed weather at Logan to 2023, day-before forecasts from 2024 (ADR-003), predicted tides, the calendar and the static layers, each cut at 6 PM the evening before. Details: [docs/feature-table.md](../docs/feature-table.md).
- **Bias slicing.** `bias_slicing` compares requests per capita, missing locations, surge rates and label coverage across slices: each neighborhood against the rest, ACS poverty, race and ethnicity and limited-English shares above or below the median neighborhood, the flood zone, and the legacy against the new 311 system (#32). It uses Fairlearn's `MetricFrame` and writes `slices.csv`, `gaps.csv` and `report.md` to `data/interim/reports/bias/`; runbook, "Bias slicing (#32)". The reviewed results are in [reports/bias/report.md](reports/bias/report.md): 115 of 338 gaps significant (four-fifths ratio under 0.8 and p under 0.01), with two student-area diagnostics. Mitigation, with before and after numbers, is in [Bias detection and mitigation](#bias-detection-and-mitigation) (#33).
- **Schema and statistics.** `schema_and_statistics` writes each processed table's schema and summary statistics, Great Expectations data docs, and `drift.json` with the shifts from the previous run (#35).
- **Alerts.** A failed task logs one `ALERT` line naming the task, the run and the error, and posts it to Slack when `SLACK_ALERT_WEBHOOK` is set (#34).

## Environment setup

You need:

- Python 3.12 (ADR-013). [uv](https://docs.astral.sh/uv/) creates a 3.12 venv if you do not have one.
- Docker Desktop, or Docker Engine 25+ with the Compose plugin, for the Airflow run. Give Docker at least 4 GB of memory; 8 GB is better. A task killed for memory shows `SIGKILL` or exit code `-9` or `137` in its log; raise Docker's memory or put `LEGACY_PARALLEL=2` in `.env`.
- About 2.5 GB of free disk for the raw and processed data.
- A bash shell. On Windows, use WSL or Git Bash.

Clone the repo and create the venv from its root:

```bash
git clone https://github.com/PritKalariya/boston-resilience-twin.git
cd boston-resilience-twin
uv venv --python 3.12 --seed .venv && source .venv/bin/activate
pip install -r Data-Pipeline/requirements.txt
```

The install took 34 seconds. The pins come from the Airflow 3.3.2 constraints for Python 3.12, so the same versions run on the host and in the containers (ADR-022).

### API keys

Most steps need no key. Three weather tasks (#7) do, and without them the DAG run fails before `validate_raw`:

| Task | Needs |
|---|---|
| `ingest_noaa_logan` | `NOAA_CDO_TOKEN` |
| `ingest_nws_forecasts`, `ingest_nws_alerts` | `NWS_USER_AGENT` |

`feature_table` reads the NOAA download, so it needs the token too.

To get your own:

1. **NOAA CDO token:** request one at https://www.ncdc.noaa.gov/cdo-web/token. It comes by email within a few minutes.
2. **NWS user agent:** no sign-up. Any string with an app name and your email, for example `(boston-resilience-twin, you@example.org)`.
3. **Census key (optional):** request one at https://api.census.gov/data/key_signup.html, then activate it from the link in the email. No step calls the Census API: the ACS figures the bias slices use come from Analyze Boston's population tables (`config/static_layers.csv`). `docs/data-access.md` has a request to check the key.

`ingest_tides`, `ingest_open_meteo` and `ingest_alert_history` need no key. `SLACK_ALERT_WEBHOOK` is optional too (Run it in Airflow).

Copy the template and put each value in `.env`, in single quotes:

```bash
cp .env.example .env
```

On Linux, also set your user id, so the files Airflow writes stay yours. This edits the one line and keeps the rest of `.env` (macOS and Windows skip it):

```bash
sed -i "s/^AIRFLOW_UID=.*/AIRFLOW_UID=$(id -u)/" .env
```

```
NOAA_CDO_TOKEN='your-token'
NWS_USER_AGENT='(boston-resilience-twin, you@example.org)'
CENSUS_API_KEY='your-key'
```

`.env` is gitignored; never commit it. If the stack is already running, `docker compose up -d --wait` picks up the new values. A task whose key is missing fails at once, without retrying, and names it: `ingest_noaa_logan cannot start: NOAA_CDO_TOKEN not set (add to .env, ...)`. More detail, and one request per API to check that a key works: [docs/data-access.md](../docs/data-access.md).

## Get the raw data

**The 311 files.** Analyze Boston publishes one CSV per legacy year and one export for the new system. `ingest_311.py` looks up each file in the city's catalog by the resource id in `config/ingest_311_sources.csv` and downloads it to `Data-Pipeline/data/raw/311/`:

```bash
python Data-Pipeline/scripts/ingest_311.py
```

13 files, 1.7 GB, 82 seconds. It prints one line per file (`downloaded`, `updated` or `skipped`, with rows and the reason). A second run downloads only what is due and changed, so it is safe to repeat. The schedule state is in `Data-Pipeline/data/state/311/`. If you skip this, the DAG's `ingest_legacy_311` and `ingest_new_311` tasks do the same download on its first run. More options (`--dry-run`, `--only`, `--force`): runbook, "311 ingestion".

**The static layers** (tracts, neighborhoods, population, flood zones) download on the first run of `static_layers.py --download` in the next section, or of the `ingest_static_layers` task in Airflow.

**Weather, tides and alerts** download in the DAG (next sections). The 311 steps below do not read them; the feature table does.

## Run it step by step

From the repo root, with the venv active:

```bash
export BRT_AS_OF=$(TZ=America/New_York date +%F)   # the as-of date every stage reads (ADR-039)
python Data-Pipeline/scripts/static_layers.py --download
python Data-Pipeline/scripts/validate_data.py --stage raw
python Data-Pipeline/scripts/legacy_311.py
python Data-Pipeline/scripts/new_311.py
python Data-Pipeline/scripts/map_311.py
python Data-Pipeline/scripts/spatial_join.py
python Data-Pipeline/scripts/validate_data.py --stage processed
python Data-Pipeline/scripts/daily_counts.py
python Data-Pipeline/scripts/schema_stats.py
python Data-Pipeline/scripts/pipeline_steps.py surge_labels
```

| Step | Writes | Time | Peak memory | Result |
|---|---|---|---|---|
| `static_layers.py --download` | `data/interim/static/`, `docs/data/static-layers.csv` | 19 s | 1.4 GB | 9 layers |
| `validate_data.py --stage raw` | `data/interim/validation/raw.json` | 27 s | 0.7 GB | 144 of 144 checks pass |
| `legacy_311.py` | `data/interim/legacy_311.parquet` | 30 s | 1.5 GB | 3,039,617 rows, 0 dropped |
| `new_311.py` | `data/interim/new_311.parquet` | 1 s | 0.2 GB | 77,112 rows, 0 dropped |
| `map_311.py` | `data/interim/311_combined.parquet`, `docs/data/change-points.csv` | 5 s | 2.2 GB | 3,115,423 rows |
| `spatial_join.py` | `data/interim/311_located.parquet` | 4 s | 2.2 GB | 99.1% placed in a neighborhood |
| `validate_data.py --stage processed` | `data/interim/validation/processed.json` | 10 s | 2.0 GB | 55 of 55 checks pass |
| `daily_counts.py` | `data/processed/daily_counts.parquet` | 2 s | 1.2 GB | 310,680 cells, 215,878 requests |
| `schema_stats.py` | `data/processed/stats/` | 8 s | 2.6 GB | schema, statistics, data docs, `drift.json` |
| `pipeline_steps.py surge_labels` | `data/processed/labels.parquet` | 6 s | 0.3 GB | 103,560 cells, 94,680 labeled, 3,557 surges (3.76%) |

`pipeline_steps.py <step>` runs any DAG step for the full build with the DAG's own paths and checks; it is what the DVC stages call. The feature table runs the same way (`pipeline_steps.py feature_table`) once the weather, tide and alert downloads are there, which needs `NOAA_CDO_TOKEN`; without it the step stops with `feature_table cannot start: missing .../raw/weather/noaa_logan`.

If `static_layers.py --download` stops with `... could not be read as a vector layer`, the open data portal sent a short reply instead of the file. Delete that file in `Data-Pipeline/data/raw/static/` and run `python Data-Pipeline/scripts/static_layers.py --download` again; the other layers are kept.

Each script prints a table you can check against the source: rows read and dropped per file, unmapped categories, placement by year, and how the daily total reconciles with the combined table, line by line. On a first run `schema_stats.py` prints `first run, nothing to compare with`; after that it lists the shifts from the previous run beyond the thresholds in `config/stats_thresholds.csv`. Open `data/processed/stats/data_docs/index.html` in a browser to see the statistics. Paths are under `Data-Pipeline/`. All of `Data-Pipeline/data/` is gitignored.

Two of these write tracked files in `docs/data/`. On fresh data, `git diff docs/data` shows the new retrieval dates in `static-layers.csv` (the file hashes match) and any switch date the city's newest records moved in `change-points.csv`. Keep the committed version with `git checkout docs/data` unless you mean to update it.

Then the tests and the lint, as CI runs them:

```bash
python -m pytest Data-Pipeline/tests
pip install ruff==0.17.2 && ruff check .
```

973 tests pass and 14 skip in 44 seconds; the skipped ones are the DAG tests, which need Airflow. To run all of them with coverage, in the Airflow image on Python 3.12 (#38):

```bash
docker compose run --rm --build test
```

999 passed and 1 skipped in about 160 seconds (2026-10-28, with #33), with 97.8% line coverage of `Data-Pipeline/scripts/`; the run fails below 70% (`.coveragerc`). On a host Python 3.12, `python -m pytest Data-Pipeline/tests` gives 986 passed and 14 skipped: the DAG tests and the test-service checks need the Airflow image. They never reach the network (`tests/conftest.py` fails any test that tries).

## Run it in Airflow

Start the stack from the repo root. On Linux, set `AIRFLOW_UID` first ([API keys](#api-keys) has the `sed` line).

```bash
docker compose up -d --build --wait
docker compose ps -a
docker compose exec airflow-scheduler airflow dags list-import-errors
```

The first start builds the Airflow image and took 1m47s. `docker compose ps -a` shows four services `(healthy)` and `airflow-init` as `Exited (0)`; `list-import-errors` prints `No data found`. The UI is at http://localhost:8080, login `airflow` / `airflow` (local defaults).

With the keys in `.env`, unpause the DAG and trigger the full build:

```bash
docker compose exec airflow-scheduler airflow dags unpause daily_pipeline
docker compose exec airflow-scheduler airflow dags trigger daily_pipeline -r full-build
docker compose exec airflow-scheduler airflow dags list-runs daily_pipeline
docker compose exec airflow-scheduler airflow tasks states-for-dag-run daily_pipeline full-build
```

It writes to `Data-Pipeline/data/interim/` and `processed/`, the same files as the step-by-step run. If the 311 files are not there yet, the first run downloads them (82 seconds above). The first run also downloads the Open-Meteo history (92 seconds) and the alert history: 14 seconds for the yearly files, then about 20 minutes for the 1,134 first bulletins the alert features read their start times from (#107). Later runs fetch only what is new. The legacy years parse side by side, at most 4 at a time; that change took the full build from 124 to 73 seconds ([Pipeline performance](../README.md#pipeline-performance-37) in the root README has the Gantt charts).

**Without the keys** a triggered run fails: `ingest_noaa_logan`, `ingest_nws_forecasts` and `ingest_nws_alerts` fail at once, and `validate_raw` and every task after it are `upstream_failed`. Marking only those three as successful is not enough: `feature_table` then stops with `feature_table cannot start: missing .../raw/weather/noaa_logan`. To run everything else, mark all four with `dags test`, which runs the tasks one at a time in the scheduler container. Pause the DAG first: while it is unpaused, the scheduler also picks up the run `dags test` creates, runs the keyed tasks itself, and they fail and leave `validate_raw` `upstream_failed`, so the test stops with `invalid_state`. It is a race, so it can pass on one machine and fail on another. The same goes for every `dags test` and `tasks test` command below; unpause only for a triggered run.

```bash
docker compose exec airflow-scheduler airflow dags pause daily_pipeline
docker compose exec airflow-scheduler airflow dags test daily_pipeline --mark-success-pattern '^(ingest_(noaa_logan|nws_forecasts|nws_alerts)|feature_table)$'
```

That is how the fresh-clone run was done on 2026-10-27: 227 seconds, run state `success`, with the downloads from an earlier run on disk. Every other task ran, `surge_labels` and `bias_slicing` included. That run also picked up the city's daily update: `ingest_311` logged `legacy_2026 updated 190904 190800` and replaced only `2026.csv` and `new_system.csv`.

The DAG has 29 tasks, and all of them run code: `check_range`; the downloads `ingest_legacy_311`, `ingest_new_311`, `ingest_static_layers`, `ingest_noaa_logan`, `ingest_nws_forecasts`, `ingest_nws_alerts`, `ingest_tides`, `ingest_open_meteo` and `ingest_alert_history`; `validate_raw`; `parse_legacy_311` (one task instance per legacy year) and `merge_legacy_311`; `parse_new_311`, `combine_311`, `spatial_join`, `daily_counts`, `surge_labels`, `feature_table`, `validate_processed`, `schema_and_statistics`, `bias_slicing`; `push_data` and `forecast_rows` (#160), which writes rows only in an evening run ([Evening forecast inputs](#evening-forecast-inputs)); the evening run's `write_manifest`, `score_forecast` and `evening_summary` (#162); `evening_brief` (#173); and `write_history` (#239). The evening tasks skip everywhere but airflow-vm. `PLANNED` in `scripts/pipeline_steps.py`, which held the placeholders, is now empty.

The `ingest_*` tasks retry twice on a network error, about 5 to 10 and then 10 to 15 minutes apart. A missing input or key fails a task at once, since a retry cannot fix it.

Each task logs one line with its run id, rows in and rows out, for example `run full-build task combine_311: rows in 3,116,729, rows out 3,115,423 in 6.4 s`. Logs, with everything each script printed, are in `Data-Pipeline/logs/dag_id=daily_pipeline/run_id=<run>/task_id=<task>/`. A failed task also logs `ALERT daily_pipeline.<task> failed in run <run> (try n): <error>`; with `SLACK_ALERT_WEBHOOK` in `.env` the same line goes to Slack (runbook, "Pipeline alerts (Slack)").

To stop the stack:

```bash
docker compose down
```

### The evening run on airflow-vm (D8)

Every evening airflow-vm publishes tomorrow's forecast for the 24 neighborhoods (#162, ADR-041). Only the VM does this. Its `.env` holds the live switch `BRT_EVENING_RUN='1'`, which the startup script renders. Anywhere else (a laptop, CI, the test service), `daily_pipeline` has no schedule and runs only when triggered, and its five publishing tasks (`write_manifest`, `score_forecast`, `evening_summary`, `evening_brief`, `write_history`) skip, so nothing there needs our cloud. `forecast_rows` still writes tomorrow's rows in a full-build run triggered between 18:00 and midnight Boston (#160, [Evening forecast inputs](#evening-forecast-inputs)).

**What it does,** in Boston time:

| When | What runs | What it does |
|---|---|---|
| 17:00 | `brt-code-sync.timer`, which runs `scripts/code_sync.py` | Pulls `main`, and rebuilds the stack only when one of its inputs changed, such as `docker-compose.yaml` or `requirements.txt`. While a `daily_pipeline` run is queued or in progress it waits for the next 17:00. Every step ends before 18:00 (ADR-040, ADR-048). |
| 18:05 | `daily_pipeline` | The full build, and `forecast_rows`: tomorrow's 24 rows, from what was known by 6 PM (#160). |
| When `validate_processed` and `forecast_rows` have ended | `write_manifest` | Writes the data manifest: the commit, the run, and the labels, features and rows the forecast uses, each by md5 (`manifest/v1`). |
| Then | `score_forecast` | Sends the rows to `brt-model`'s `POST /predict` as `airflow-vm-sa`, and writes the forecast file (`forecast/v1`). |
| Then | `evening_summary` | Posts one Slack message: the forecast date, the flagged neighborhoods, the model and data versions, how long the run took, and the file. |
| Beside the summary | `evening_brief` | Asks `brt-agent` for the brief of the forecast just written, and posts it to Slack under "Daily brief". It keeps the evening's count of Gemini calls: at most 3 a request and 10 an evening (#173, ADR-044). |
| Beside the scoring, after `write_manifest` | `write_history` | Counts the labels the manifest names, up to its `last_final_label_date`, into `forecasts/history.json` for the map page's History tab (`history/v1`, #239). It never replaces the file of a newer evening. |
| 20:00 | `forecast_check` | Fails, and so alerts, when tomorrow's forecast file is not in the bucket. |

- The five publishing tasks wait for neither `push_data` nor the reports, so a failed report does not hold up the forecast. A brief that is not published fails `evening_brief` alone, and a history that cannot be written fails `write_history` alone: the forecast and the summary stand.
- Only that evening's full-build run, started before midnight Boston, publishes. A daytime or back-dated run, a slice, and a run that starts at or after midnight (ADR-048) publish nothing. So a VM that was off all evening does not publish that forecast the next morning.
- A failed task alerts Slack, as every task does.

**How to run it.** On airflow-vm it runs itself. The runbook has the operating steps: "Update after a merge to main" for the code sync, and "The evening run (#162, ADR-041)" for the schedule, turning it on and off, a missed evening, a rerun, the history file by hand, and reading an evening's outputs. Without our cloud, the tests run each part against fakes of the bucket, the model and agent services, the metadata server and Slack. Run them in the compose `test` service, so the DAG tests run too:

```bash
docker compose run --rm test Data-Pipeline/tests/test_code_sync.py Data-Pipeline/tests/test_evening_run.py Data-Pipeline/tests/test_data_bucket.py Data-Pipeline/tests/test_live_manifest.py Data-Pipeline/tests/test_forecast_scoring.py Data-Pipeline/tests/test_agent_brief.py Data-Pipeline/tests/test_history_file.py Data-Pipeline/tests/test_daily_pipeline.py --no-cov -q
```

On 2026-12-07, with the history file (#239), it printed `237 passed`, with none skipped, so the DAG tests ran.

**What it produces, and where it lives.** `as_of` is the evening's date, and `forecast_date` is the next day. The formats are the contracts in [docs/contracts/](../docs/contracts/): `forecast-file.md`, `data-manifest.md`, `predict.md` and `history-file.md`.

| Output | Where it lives |
|---|---|
| The forecast file: one row per neighborhood, with its surge probability, its flag (`prediction`), the threshold, and the model and data versions | `gs://boston-resilience-twin-data/forecasts/<forecast_date>.parquet`. A rerun replaces it. |
| The same rows as JSON, for anyone | `brt-web`: `GET /forecasts/<forecast_date>`, and the map page at `/` ([Serving README](../Serving/README.md), [Frontend README](../Frontend/README.md)) |
| The data manifest | `gs://boston-resilience-twin-data/manifests/<as_of>.json`, copied to `manifests/latest.json` unless that file already names a newer evening. The forecast's `data_version` is `sha256:` plus the sha256 of this file. |
| The labels, features and rows the manifest names | The DVC remote in the same bucket, at `dvc/files/md5/<2 hex>/<30 hex>`, uploaded by the run. Nothing in git points at them, so `dvc gc -c` must never run on that remote. |
| Copies on the VM | `Data-Pipeline/data/forecast/<as_of>/`: `features.parquet` (the rows), `manifest.json`, `forecast.parquet`, and `brief_calls.json`, the evening's count of Gemini calls |
| The daily brief | `gs://boston-resilience-twin-data/forecasts/<forecast_date>.brief.json`, which `brt-agent` writes once its critic passes the brief ([Agents README](../Agents/README.md)) |
| The history file: every final day's storm requests citywide, their usual level and the neighborhoods in surge, and each neighborhood's surge days by year | `gs://boston-resilience-twin-data/forecasts/history.json`, which each evening replaces unless it already names a newer evening. Its `data_version` is the manifest's. |
| The Slack summary and the brief's text | The channel of the `slack-alert-webhook` secret, which the alerts use too |
| Task logs | `Data-Pipeline/logs/dag_id=daily_pipeline/run_id=<run>/task_id=<task>/` on the VM |

**The first evenings.** Run `scheduled__2026-12-04T23:05:00+00:00` published `forecasts/2026-12-05.parquet` at 18:52 Boston. Run `scheduled__2026-12-05T23:05:00+00:00` published `forecasts/2026-12-06.parquet` at 18:28 Boston. The runbook's "Run a DAG from the CLI" has their task times.

**Settings.** `config/evening_run.csv` holds the model and agent services' URLs and timeouts, the retry waits and the brief's call cap, and changes only by reviewed PR. The model service is Serving's (#161, ADR-038), and the agent service is `Agents/` (#173, ADR-044).

## Small run: one year

The DAG takes two params, `start` and `end`, both inclusive. Any range other than the full one is a slice, written to `Data-Pipeline/data/slices/<start>_<end>/` so it never overwrites the full build:

```bash
docker compose exec airflow-scheduler airflow dags trigger daily_pipeline -r slice-2025 -c '{"start": "2025-01-01", "end": "2025-12-31"}'
docker compose exec airflow-scheduler airflow tasks states-for-dag-run daily_pipeline slice-2025
```

Without the keys, pause the DAG and add `--mark-success-pattern` as above (`airflow dags test daily_pipeline -c '{"start": "2025-01-01", "end": "2025-12-31"}' --mark-success-pattern ...`); that run took 45 seconds, state `success`: 26,280 cells in `daily_counts` and 8,760 in `surge_labels`. Labels and features read the full build's daily counts, since a label compares a day with the 3 years before it, so run the full build first. The downloads are the same for every range, so a slice refreshes `data/raw/` too. In the UI, Trigger opens a form with the two dates. `start` must be 2015-01-01 or later and `end` on or after it; an empty `end` means through the latest data. A bad range fails at `check_range`. Delete the slice's folder when you are done.

The counts step takes the same range on the host (2 seconds, 26,280 cells):

```bash
python Data-Pipeline/scripts/daily_counts.py --start 2025-01-01 --end 2025-12-31 --out Data-Pipeline/data/slices/daily_counts_2025.parquet
```

## Evening forecast inputs

On the evening of an as-of date A, the pipeline builds the rows the model scores for tomorrow, D = A + 1, from what is known at the 18:00 Boston cutoff (`forecast_cutoff_local` in `config/labels_features.csv`; ADR-003, ADR-039).

**One as-of date per run.** Every task reads the run's as-of date: the DAG's `as_of` param, or by default the Boston date of the run's `run_after`, the time it was scheduled or triggered, so a run that crosses UTC midnight keeps one date. The downloads take it as `--as-of`, and the DVC stages as `--as-of` or `BRT_AS_OF`; a stage with neither stops instead of reading the clock.

**What an evening run adds to the #160 inputs.** The evening run of A is the one whose `run_after` falls from 18:00 up to midnight Boston on A ([Is it an evening run?](../docs/runbook/evening-inputs.md#is-it-an-evening-run)). Of the #160 inputs, it does three things no other run does:

- `ingest_alert_history` checks the alert pull against the NWS snapshot `ingest_nws_alerts` took first (`--check-nws`, ADR-014; "Evening freshness check" in [Surge labels and features (#16)](../docs/runbook/data-pipeline.md#surge-labels-and-features-16)).
- `ingest_open_meteo` (`--evening`) stores the day-before GFS answer for A to A + 2 as the evening saw it, for the parity check. Every run already downloads that set through tomorrow, and tide predictions run to A + 2.
- `forecast_rows` writes tomorrow's rows with `feature_table`'s own code and leakage checks, or stops before writing ([When an evening run fails](../docs/runbook/evening-inputs.md#when-an-evening-run-fails)).

Any other run, a slice included, builds the history only: `forecast_rows` logs `... is not an evening run of the full build, so tomorrow's rows are not written` and still ends `success`.

**On airflow-vm** `daily_pipeline` runs itself every day at 18:05 Boston, so each scheduled run there is an evening run, and three tasks of #162 then publish the forecast ([The evening run (#162, ADR-041)](../docs/runbook/airflow-vm.md#the-evening-run-162-adr-041)).

**Anywhere else, run it in Airflow** between 18:00 and midnight Boston, with the stack up and the keys in `.env` ([Run it in Airflow](#run-it-in-airflow)):

```bash
docker compose exec airflow-scheduler airflow dags trigger daily_pipeline -r evening-$(TZ=America/New_York date +%F)
docker compose exec airflow-scheduler airflow tasks states-for-dag-run daily_pipeline evening-$(TZ=America/New_York date +%F)
```

On 2026-12-02 the run `evening-2026-12-02`, triggered at 21:37 Boston in the local stack on main at e15e283 (before #162's three tasks), ended with every task `success` (`states-for-dag-run`, rechecked on 2026-12-06). In the local stack `push_data` skips, since compose mounts no Google credentials, and the data stays in the local DVC cache. `forecast_rows` wrote the 24 rows for 2026-12-03.

**Or run it by hand**, between 18:00 and midnight Boston, from the repo root with the venv active. `.env` reaches only the containers and the scripts read the keys from the environment (`credentials.py`), so the first two lines put the as-of date and the two keys in the shell. With the data for that date built as [DVC and reproducibility](#dvc-and-reproducibility) shows, the last four lines are the evening steps:

```bash
export BRT_AS_OF=$(TZ=America/New_York date +%F)
eval "$(grep -E '^(NOAA_CDO_TOKEN|NWS_USER_AGENT)=' .env)" && export NOAA_CDO_TOKEN NWS_USER_AGENT
python Data-Pipeline/scripts/pipeline_steps.py ingest_nws_alerts
python Data-Pipeline/scripts/alert_history.py --raw-dir Data-Pipeline/data/raw/nws_alerts --state-dir Data-Pipeline/data/state/nws_alerts --map docs/data/alert-map.csv --out Data-Pipeline/data/interim/nws_alerts.parquet --download --as-of $BRT_AS_OF --check-nws Data-Pipeline/data/raw/weather/nws_alerts --settings Data-Pipeline/config/labels_features.csv
python Data-Pipeline/scripts/open_meteo.py --config Data-Pipeline/config/open_meteo.csv --raw-dir Data-Pipeline/data/raw/open_meteo --state-dir Data-Pipeline/data/state/open_meteo --attribution Data-Pipeline/data/state/open_meteo/open-meteo.csv --as-of $BRT_AS_OF --evening
python Data-Pipeline/scripts/forecast_rows.py --as-of $BRT_AS_OF
```

`pipeline_steps.py` never runs a step as an evening run, so the last three are the scripts with the arguments the evening tasks pass. `dvc repro` updates `Data-Pipeline/dvc.lock` in your working copy; keep the committed one with `git checkout Data-Pipeline/dvc.lock` ([DVC and reproducibility](#dvc-and-reproducibility)). On 2026-12-02 at 21:37, the as-of export and the last four lines, run on a separate copy of the data after that evening's Airflow build, wrote a `features.parquet` equal to the Airflow run's, value for value. The key export came in with #208's review; run on 2026-12-06, it set both keys. It needs each value quoted when it has a space, as `.env.example` shows for `NWS_USER_AGENT`.

**What it produces**, under `Data-Pipeline/data/`, gitignored and outside DVC:

| File | Written by | Holds |
|---|---|---|
| `forecast/<as_of>/features.parquet` | `forecast_rows` | tomorrow's rows: one per neighborhood, all 24, sorted by `unit`; `unit`, `forecast_date`, `as_of` and the catalog's `use_in_model = yes` inputs, nothing else. These are the `/predict` request rows ([docs/contracts/predict.md](../docs/contracts/predict.md#the-forecast-rows-file)), sent as they are |
| `state/open_meteo/day_before_ncep_gfs_global/evening/<as_of>.json` | `ingest_open_meteo --evening` | the GFS answer for A to A + 2, byte for byte |
| `state/open_meteo/day_before_ncep_gfs_global/evening/_captures.jsonl` | `ingest_open_meteo --evening` | one line per answer: as-of date, fetch time, request URL, SHA-256 |

The rows file is not a DVC output, so `push_data` does not wait for it. On airflow-vm the same files are under `/opt/boston-resilience-twin/Data-Pipeline/data/`, and the evening run's `write_manifest` (#162) sends the rows file to the bucket.

**Parity.** Once D is over, `forecast_parity.py` compares each stored evening answer with the archive, through the same availability rule. How to run it, its last result and what an exit 1 means: [Parity](../docs/runbook/evening-inputs.md#parity). Checking tomorrow's rows and each stop message with its fix: [docs/runbook/evening-inputs.md](../docs/runbook/evening-inputs.md).

## Code structure

```
Data-Pipeline/
├── dags/
│   ├── daily_pipeline.py        the pipeline DAG: one task per step, and the evening run (#162)
│   ├── forecast_check.py        the 20:00 check that tomorrow's forecast file is in the bucket (#162)
│   └── hello.py                 smoke test for the stack
├── scripts/                     one module per step, each also a CLI
│   ├── pipeline_steps.py        each step's inputs, outputs and arguments; run_step, log line
│   ├── ingest_311.py            download the 311 files on their schedule
│   ├── static_layers.py         download and reproject the static layers
│   ├── noaa_logan.py            NOAA daily observations at Logan (#7)
│   ├── nws.py                   NWS forecasts and alerts (#7)
│   ├── tides.py                 Boston tide gauge, observed and predicted (#7)
│   ├── raw_fetch.py             shared download helpers for the weather scripts
│   ├── open_meteo.py            Open-Meteo history and archived forecasts (#8)
│   ├── open_meteo_forecast.py   reads the archived day-before forecasts for the features
│   ├── period_files.py          which stored year and half-year files the feature readers use
│   ├── alert_history.py         NWS alert history from the Iowa Environmental Mesonet (ADR-014)
│   ├── legacy_311.py            parse the legacy yearly files
│   ├── new_311.py               parse the new-system export
│   ├── map_311.py               category map, switch dates, combine both systems
│   ├── spatial_join.py          place requests in tracts and neighborhoods
│   ├── daily_counts.py          neighborhood x day x storm group counts
│   ├── surge_labels.py          surge labels per neighborhood and day (#16)
│   ├── bias_slicing.py          bias slices and their tests (#32)
│   ├── bias_mitigation.py       before and after numbers for the self-relative lags (#33)
│   ├── feature_table.py         the cutoff-safe feature table (#16), with weather_features.py and tide_features.py
│   ├── forecast_rows.py         tomorrow's rows for the evening forecast (#160)
│   ├── forecast_parity.py       evening GFS answers against the archive (#160)
│   ├── validate_data.py         Great Expectations checks, raw and processed
│   ├── schema_stats.py          schema, statistics and drift of the processed tables
│   ├── alerts.py                failure alert line, to the log and Slack
│   ├── credentials.py           read API keys from the environment
│   ├── dvc_push.py              dvc push, skipped without bucket access (failed with --require-access)
│   ├── dvc_stages.py            writes dvc.yaml from step_plan (#18)
│   ├── code_sync.py             airflow-vm's 17:00 pull and rebuild (#162, ADR-040)
│   ├── evening_run.py           the evening run's live switch, settings and Slack summary (#162)
│   ├── data_bucket.py           the data bucket, any refusal a NoBucketAccess (#162)
│   ├── live_manifest.py         the evening's manifest and its three files (#162)
│   ├── forecast_scoring.py      /predict, the forecast file and the 20:00 check (#162)
│   ├── agent_brief.py           the evening brief: brt-agent's /brief, the call cap, the Slack post (#173)
│   ├── history_file.py          forecasts/history.json for the map page's History tab (#239)
│   ├── after_switch.py          analysis behind ADR-021
│   ├── live_baselines.py        analysis behind ADR-005
│   ├── compare_units.py         analysis behind ADR-004
│   └── measure_311.py           reconciliation with the published counts
├── config/                      every tunable value, changed only by reviewed PR
│   ├── ingest_311_sources.csv     311 resource ids and download schedule
│   ├── published_311_counts.csv   published row counts of the 311 files
│   ├── static_layers.csv          sources of the static layers
│   ├── open_meteo.csv             Open-Meteo sets
│   ├── stats_thresholds.csv       drift thresholds for schema_stats
│   ├── surge_rules.csv            surge label rules
│   ├── labels_features.csv        label and feature settings (cutoff, windows)
│   ├── feature_catalog.csv        every feature column and where it comes from
│   ├── bias_slicing.csv           slice thresholds and test settings
│   ├── placeholder_locations.csv  the City Hall placeholder point
│   ├── processing.csv             after_switch_policy (ADR-021)
│   ├── evening_run.csv            the model and agent services' URLs and timeouts, retry waits, the brief's call cap (#162, #173)
│   └── validation_bounds.csv      Great Expectations bounds
├── reports/bias/                bias results: report.md, slices.csv, gaps.csv (#32); mitigation.md, mitigation.csv (#33)
├── tests/                       pytest, with small fixture files
├── data/                        gitignored: raw/, state/, interim/, processed/, slices/, forecast/
├── logs/                        gitignored: Airflow task logs
├── dvc.yaml, dvc.lock           DVC stages, generated from step_plan (#18), and their hashes
└── requirements.txt             pinned from the Airflow 3.3.2 constraints
```

The DAG holds no logic of its own. Each task calls `pipeline_steps.run_step`, which checks the inputs and keys, deletes the old outputs (except the downloads, which the ingest scripts replace only when the source changed), runs the script's `main()` with the arguments in `step_plan`, checks the outputs and logs the line above. So a script runs the same way from the shell and from Airflow, and the tests call the same functions.

Outside this folder: [docker-compose.yaml](../docker-compose.yaml) and [airflow.Dockerfile](../airflow.Dockerfile) for the stack, [docs/data/](../docs/data/) for the category map, switch dates and [data card](../docs/data/data-card.md), [docs/decisions/](../docs/decisions/) for the ADRs and [docs/runbook/](../docs/runbook/README.md) for operating steps and fixes.

## DVC and reproducibility

**DVC.** `Data-Pipeline/dvc.yaml` holds the pipeline's stages (#18, ADR-024): the same steps the DAG runs, for the full build, from the downloads to `processed/labels.parquet` and `processed/features.parquet`. `scripts/dvc_stages.py` writes it from `step_plan`, so each step is defined once, and every stage runs `python scripts/pipeline_steps.py <step>`, the same `run_step` the DAG task calls. `dvc.lock` records the hash of every input and output of the last full build. Run DVC from `Data-Pipeline/`:

```bash
cd Data-Pipeline
dvc remote list
dvc dag
export BRT_AS_OF=$(TZ=America/New_York date +%F)   # the as-of date every stage reads (ADR-039)
dvc repro daily_counts
dvc repro daily_counts
```

`dvc remote list` prints `gcs  gs://boston-resilience-twin-data/dvc  (default)` (#19). On the fresh clone's data, the first `dvc repro daily_counts` ran the 20 stages it needs in 63 seconds, and the second printed `Data and pipelines are up to date.` **Without bucket access** (a grader), skip `dvc pull` and rebuild everything with `dvc repro`, which needs `NOAA_CDO_TOKEN` and `BRT_AS_OF` (about 2 GB of downloads; 630 seconds in Kirtan's clean-clone run). Your download is newer than the one `dvc.lock` pins (the 2026 and new-system 311 files change daily), so your row counts and hashes will differ a little from ours; that is new data, not a reproducibility failure. If `ingest_static_layers` stops with `... could not be read as a vector layer`, delete that file in `Data-Pipeline/data/raw/static/` and run `dvc repro` again; it resumes from that stage. `dvc repro` updates `dvc.lock` in your working copy; keep the committed one with `git checkout dvc.lock`.

`push_data` runs `scripts/dvc_push.py`. Without access to the team bucket, a grader's own machine included, it logs `dvc push skipped: no Google credentials ...` and succeeds, so the run does not fail on it. Only on airflow-vm, where `BRT_EVENING_RUN=1`, does a lost bucket fail it instead (#162). From a shell, `python Data-Pipeline/scripts/dvc_push.py --require-access` does what the VM's task does: it fails, instead of skipping, when the bucket cannot be reached. To run it alone, pause the DAG first, as for `dags test`:

```bash
docker compose exec airflow-scheduler airflow dags pause daily_pipeline
docker compose exec airflow-scheduler airflow tasks test daily_pipeline push_data
```

Team members log in once with `gcloud auth application-default login`; then, in `Data-Pipeline/`, `dvc pull` fetches the data the committed `dvc.lock` names and `dvc repro` prints `Data and pipelines are up to date.` A pull of two outputs in a clean clone (`dvc pull daily_counts surge_labels`) fetched both, 310,752 and 103,584 rows.

**Data versions (#40).** Each commit that changes `dvc.lock` is a data version: the first was `a86e6e5` (#18), then `0812b8b` (#94), and #98 refreshed it again. From `Data-Pipeline/`:

```bash
git log --oneline -- dvc.lock          # the data versions, newest first
dvc diff a86e6e5 0812b8b               # 49 files changed between the first two
git checkout a86e6e5 -- dvc.lock && dvc pull     # the previous version
git checkout HEAD -- dvc.lock && dvc checkout    # back to the current one
```

All four were run in a clean clone on 2026-10-27, with team credentials: the previous version pulled in 11 seconds and switching back took 1 second, ending with `Data and pipelines are up to date.` Labels are identical in the two versions; the features and the 311 tables differ, with the same row counts. A DAG run writes newer files but does not update `dvc.lock`: the next version is a DAG run (or the ingest steps) followed by `dvc repro`, a push and a commit of `dvc.lock`. The runbook, "Data versions (#40)", has the steps.

**Reproducibility.**

- Python 3.12 and every package pinned (ADR-013, ADR-022); the Airflow image is built from the same `requirements.txt`.
- Every tunable value is a reviewed file in `config/` or `docs/data/`, not a constant in code.
- Each script prints counts you can check against the source, and the counts step asserts that its total reconciles with the combined table.
- Re-running a step deletes its old outputs first, so a file left by an earlier run cannot pass for new output.
- The static layers are checked by SHA-256 in `docs/data/static-layers.csv`; a fresh download on 2026-10-27 matched every hash.
- `ingest_311.py` records each file's SHA-256 and row count in `data/state/311/_manifest.json`, and a run with nothing new leaves `data/raw/311/` byte for byte as it was.
- The 311 files grow every day, so a fresh download is a newer version, not the same bytes. The full fresh-clone test on another machine is [#42](https://github.com/PritKalariya/boston-resilience-twin/issues/42).

## Bias detection and mitigation

**Bias found (#32).** `bias_slicing` compares four measures across slices of the 24 neighborhoods: requests per capita, missing location, surge rate and label coverage. The slices are ACS poverty, people of color and limited-English shares above or below the median, the flood zone, and the 311 system. A tract check repeats requests per capita on the 207 tracts. 115 of 338 tests are significant ([reports/bias/report.md](reports/bias/report.md)). The main finding is about **reporting**: 311 counts reported demand, not need.

| slice | storm requests per 1,000 residents a year, 2015 to 2023 |
|---|---|
| poverty, neighborhoods | 20.5 higher-poverty vs 29.2 lower-poverty (0.70) |
| poverty, tracts | 17.8 vs 31.0 (0.57) |
| people of color, tracts | 21.2 vs 27.3 (0.78) |
| limited English, tracts | 21.2 vs 27.7 (0.76) |

**Part of the poverty gap is student share** (#126). ACS poverty counts off-campus students, and the 5 neighborhoods with at least twice the city's college share (Allston, Downtown, Fenway, Longwood, Mission Hill) file the fewest requests per resident: 11.2 against 26.6. Without them the poverty gap is 24.0 against 29.2 (0.82) in training and 0.72 in 2024. The report shows both as diagnostic slices.

The labels don't carry this gap: each neighborhood is compared with its own ADR-005 baseline, so higher-poverty neighborhoods surge about as often (3.40% against 3.76%). But 8 of the model's 31 inputs were raw 311 lag counts, so the features did carry it. The other gaps are:
- higher surge rates where more people of color or limited-English speakers live;
- very low surge rates in the smallest neighborhoods (Longwood, Chinatown, West End, South Boston Waterfront; Chinatown in 2024 and Harbor Islands with none);
- a jump in requests in the year the new 311 system took storm requests;
- missing locations, under 0.25% everywhere.

**How it was addressed (#33, [ADR-025](../docs/decisions/ADR-025-bias-mitigation.md)).**
- **Reporting: self-relative 311 lags.** `feature_table` adds `{group}_rel_last` and `{group}_rel3`, `rel7`, `rel28`: each lag over the neighborhood's own ADR-005 baseline mean, as (requests + 1) / (baseline + 1). A value of 1 is a usual day for that neighborhood, whatever it usually reports.
  - **Default inputs:** they're the default model inputs in `config/feature_catalog.csv`, and the raw lags stay in the table with `use_in_model = no`.
  - **Leakage:** the baseline uses only the same weeks of the 3 previous years, and `check_no_leakage` recomputes these features by date.
- **Labels:** documented, not changed. They're already self-relative; the worst-group recall gap (ADR-008) covers the model.
- **Small neighborhoods:** deferred to the surge rule freeze ADR, which sets the request floor m (m 5 against m 4, #16).
- **The 311 migration:** deferred to drift monitoring (ADR-008), with the switch dates. The two eras are different years, so the slice cannot separate the system from that year's weather.
- **Missing location:** documented. It's too small, and only partly measured.

**Before and after** (`scripts/bias_mitigation.py`, [reports/bias/mitigation.md](reports/bias/mitigation.md)):
- **What's compared:** each lag version's mean between the two groups of each slice (poverty, people of color, limited English, flood zone), per period, storm group and window.
- **Rows:** 90,091 labeled neighborhood-days, 3,554 of them surge days.
- **The rule:** a gap is a lower mean under 0.8 times the higher one.

| version | gaps, all labeled days | gaps, surge days |
|---|---|---|
| raw (before) | 52 of 96 | 53 of 96 |
| per capita | 45 of 96 | 64 of 96 |
| self-relative (now) | 0 of 96 | 7 of 96 |

The 7 left are surge days in 2024, the smallest sample. Both groups are above 1 there, so the storm still shows in each.

**Trade-offs.**
- **An input-level result.** Dividing by a neighborhood's own baseline puts it near 1 on an ordinary day by construction, so equal means on all days are partly expected; the surge-day numbers say more. Neither shows the model will be fairer or more accurate.
- **Size of a storm:** the model loses a storm's absolute size in requests. Population and density stay as features to recover scale, and the +1 makes tiny neighborhoods' values coarse.
- **Coverage:** the self-relative lags start just after the first labels, so 696 of 70,008 labeled training rows (0.99%, January 2016) miss at least one window. The raw lags miss none.
- **Rejected alternatives:**
  - per-capita lags keep the gap;
  - reweighting training rows leaves the features biased;
  - deferring everything to modeling gives no evidence before a model exists.
- **What Model Development checks** (ADR-025): it compares raw lags, self-relative lags, and self-relative lags plus the baseline level on 2024 validation recall per slice and the worst-group gap, and records the inputs it picks. Grading keeps watching the same groups.

## Evaluation criteria

| Criterion | Where | State |
|---|---|---|
| Proper documentation | this README, the [root README](../README.md), [runbook](../docs/runbook/README.md), [data card](../docs/data/data-card.md), [ADRs](../docs/decisions/) | done |
| Modular syntax and code | [Code structure](#code-structure): one module per step, `step_plan` for arguments | done |
| Pipeline orchestration (Airflow DAGs) | [Run it in Airflow](#run-it-in-airflow), `dags/daily_pipeline.py` | done: every step from the downloads (#6, #7, #8) to labels, features (#16) and bias slicing (#32) runs in the DAG; no placeholders left |
| Tracking and logging | the per-task log line in [Run it in Airflow](#run-it-in-airflow) (#36) | done |
| Data version control (DVC) | [DVC and reproducibility](#dvc-and-reproducibility), `dvc.yaml` and `dvc.lock` | done: remote and push task (#19), stages from the downloads to labels and features (#18), two data versions with checkout steps (#40) |
| Pipeline flow optimization (Gantt) | [Pipeline performance](../README.md#pipeline-performance-37) in the root README | done (#37): legacy years in parallel, full build 124 s to 73 s |
| Schema and statistics generation | `schema_stats.py` in [Run it step by step](#run-it-step-by-step); runbook, "Schema and statistics (every run)" | done (#35): every run, with data docs and `drift.json` |
| Anomaly detection and alerts | Great Expectations checks in [Run it step by step](#run-it-step-by-step); `ALERT` line and Slack in [Run it in Airflow](#run-it-in-airflow) | done (#17, #34) |
| Bias detection and mitigation | [Bias detection and mitigation](#bias-detection-and-mitigation); [reports/bias/report.md](reports/bias/report.md) (115 of 338 gaps significant) and [mitigation.md](reports/bias/mitigation.md); Bias slicing in [What the pipeline does](#what-the-pipeline-does); runbook, "Bias slicing (#32)"; [data card](../docs/data/data-card.md), "Reported demand, not need" | done: slicing ([#32](https://github.com/PritKalariya/boston-resilience-twin/issues/32)), the `bias_slicing` task and DVC stage; mitigation ([#33](https://github.com/PritKalariya/boston-resilience-twin/issues/33), [ADR-025](../docs/decisions/ADR-025-bias-mitigation.md)), self-relative 311 lags with before and after numbers in [Bias detection and mitigation](#bias-detection-and-mitigation) |
| Test modules | `tests/`, 999 passed and 1 skipped with 97.8% coverage (`docker compose run --rm --build test`; 986 passed and 14 skipped on a host Python), run in CI on every PR (`.github/workflows/ci.yml`) | done (#38) |
| Reproducibility | [Environment setup](#environment-setup) to [Small run](#small-run-one-year), [DVC and reproducibility](#dvc-and-reproducibility) | done here; second-machine test [#42](https://github.com/PritKalariya/boston-resilience-twin/issues/42) |
| Error handling and logging | runbook, "Run the data pipeline DAG": retries, input checks, `check_range` (#36) | done |
