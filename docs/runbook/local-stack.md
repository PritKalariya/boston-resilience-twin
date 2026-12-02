# Runbook: Local Airflow stack

## Local Airflow stack (Docker Compose)

`docker-compose.yaml` at the repo root runs Airflow 3.3.2 with LocalExecutor
and a Postgres 16 metadata database: `postgres`, a one-shot `airflow-init`,
`airflow-apiserver` (UI and API on 127.0.0.1:8080 only), `airflow-scheduler`
(also runs the tasks), and `airflow-dag-processor`. There is no triggerer: add
the official triggerer service back when the first deferrable operator lands,
since a deferred task waits forever without one.

Every Airflow service runs `brt-airflow:local`, built from `airflow.Dockerfile`
at the repo root: the `apache/airflow:3.3.2-python3.12` base image (ADR-013)
plus `Data-Pipeline/requirements.txt` installed under Airflow's constraints for
that image (ADR-022), and one system package, `libgomp1`, the OpenMP runtime
LightGBM needs to load (#107). The requirements file is the only thing copied
in; DAG and script code is bind-mounted (ADR-017).

### Rebuild the image

```bash
docker compose up -d --build --wait
```

Run it after any change to `Data-Pipeline/requirements.txt`, including one that
arrives with a `git pull`. DAG and script changes never need a rebuild. With
the requirements unchanged the build is fully cached and adds about a second,
so it is safe to use `--build` on every start.

### Start and check

```bash
echo "AIRFLOW_UID=$(id -u)" > .env   # Linux only (the VM too), once per clone
docker compose up -d --build --wait
docker compose ps -a
curl -fsS http://127.0.0.1:8080/api/v2/monitor/health
```

Without `AIRFLOW_UID`, Linux log files end up owned by uid 50000 (see Stop
and reset). macOS and Windows need no `.env`.

Healthy means: four services `(healthy)`, `airflow-init` `Exited (0)`, and
the health JSON shows `metadatabase`, `scheduler` and `dag_processor` as
`healthy`. `triggerer` is `null` because none is deployed.

Smoke test:

```bash
docker compose exec airflow-scheduler airflow dags list-import-errors
docker compose exec airflow-scheduler airflow dags unpause hello
docker compose exec airflow-scheduler airflow dags trigger hello
docker compose exec airflow-scheduler airflow dags list-runs hello
```

`list-import-errors` prints `No data found` when every DAG file imports. The
hello run reaches `success` within a minute.

### Run the data pipeline DAG

`Data-Pipeline/dags/daily_pipeline.py` chains ingestion, processing and
validation, one task per module (#22). `docker-compose.yaml` mounts the repo
under `/opt/airflow/repo` (scripts, config and `docs/data` read-only,
`Data-Pipeline/data` writable) and puts `Data-Pipeline/scripts` on
`PYTHONPATH`, so tasks import the scripts (ADR-017).

- Twenty tasks run scripts: the 311 downloads (`ingest_legacy_311` and
  `ingest_new_311`, #6), `ingest_static_layers`, `ingest_alert_history`, the
  five weather and tide downloads (`ingest_noaa_logan`, `ingest_nws_forecasts`,
  `ingest_nws_alerts`, `ingest_tides` and `ingest_open_meteo`, #7 and #8),
  `validate_raw`, `parse_legacy_311`, `parse_new_311`, `combine_311`,
  `spatial_join`, `daily_counts`, `surge_labels`, `feature_table`,
  `validate_processed`, `schema_and_statistics` and `bias_slicing`. `parse_legacy_311` runs
  once per legacy year, at most 4 at a time by default (`LEGACY_PARALLEL`),
  and `merge_legacy_311` joins the years with `legacy_311.read_years`' rule
  for repeated case ids (#37). `check_range` starts the run and `push_data`
  ends it.
- No task is a placeholder now. A task listed in `PLANNED`
  (`Data-Pipeline/scripts/pipeline_steps.py`) logs the issue that builds it and
  succeeds.
- `ingest_legacy_311` and then `ingest_new_311` refresh the raw 311 files in
  `Data-Pipeline/data/raw/311/` on their schedule, for any range (see [311 ingestion](data-pipeline.md#311-ingestion-issue-6)).

The DAG runs only when triggered. It takes two params, both inclusive:
`start` (2015-01-01 or later) and `end` (empty: through the latest data).

```bash
docker compose exec airflow-scheduler airflow dags unpause daily_pipeline
# One year, into Data-Pipeline/data/slices/2025-01-01_2025-12-31/
docker compose exec airflow-scheduler airflow dags trigger daily_pipeline -r slice-2025 -c '{"start": "2025-01-01", "end": "2025-12-31"}'
# Full build, into Data-Pipeline/data/interim/
docker compose exec airflow-scheduler airflow dags trigger daily_pipeline -r full-build
docker compose exec airflow-scheduler airflow dags list-runs daily_pipeline
docker compose exec airflow-scheduler airflow tasks states-for-dag-run daily_pipeline slice-2025
```

In the UI, Trigger opens a form with the two dates. A slice never overwrites
the full-build files that other scripts read; delete its folder in
`Data-Pipeline/data/slices/` when you are done. A slice keeps only its days,
in Boston local time (new-system times are already local, ADR-020): legacy
rows are cut right after parsing, and the combined table after combining.
The parsed new-system export stays whole, because combining needs every new
case to set the switch dates and to drop resubmitted legacy copies. So a
slice's `311_combined.parquet` holds the same rows as the full build has for
those days. A run fails at `check_range`
on a start before 2015, an end before the start, or an unknown conf key.
Each task's log, with everything its script printed, is in
`Data-Pipeline/logs/dag_id=daily_pipeline/run_id=<run>/task_id=<task>/`.
On a laptop (2026-10-24, the `brt-airflow:local` image, #68 in), the full
build took 73 s with the legacy years side by side, against 124 s one after
another, and peaked at 2.5 GiB in the scheduler container (`docker stats`).
The README's "Pipeline performance" section has the Gantt charts and numbers.
To parse fewer years at once, for example 2 on the VM if #61 shows memory is
tight, put `LEGACY_PARALLEL=2` in `.env` next to `docker-compose.yaml` and run
`docker compose up -d --build --wait`. Without it the DAG runs 4, and
Airflow's parallelism (4) caps any higher value. A value that is not a whole
number of 1 or more stops the DAG from importing; `list-import-errors` shows
why.

Logging and failures (#36):

- Every task logs one line with its run id, rows in and rows out, for example
  `run slice-2025 task combine_311: rows in 348,466, rows out 280,044 in 3.1 s`.
  Placeholders log 0 and 0, and `check_range` logs n/a. CSV inputs are
  counted as records, the way the parsers report `file_rows`
  (`legacy_311.count_records`), and parquet files from their metadata;
  `ingest_static_layers` counts only the layers in its config, and the 311
  ingest tasks count the records in the files they keep. Counting reads
  each raw CSV once more: about 1 s per yearly file in the container on a
  Windows laptop, 12 s for all 13 files on 2026-10-25 (#36).
- The `ingest_*` tasks retry twice. Airflow's exponential backoff adds a
  random spread, so the waits are about 5 to 10 minutes and then 10 to 15
  (capped). Every other task fails at once.
- A real step whose input file is missing or empty fails before its script
  runs (`InputError`), naming the file and how to get it. The DAG raises it
  as `AirflowFailException`, so even an `ingest_*` task fails at once instead
  of retrying. A script error is logged as `run <id> task <task> failed:
  <error>` and keeps its own type.
- Before a step runs, its outputs are deleted, so a file left by an earlier
  run cannot pass for new output. The 311 ingest tasks are the exception:
  their outputs are the downloads, which stay until a changed source replaces
  them. `ingest_static_layers` also deletes empty (0-byte) files in
  `Data-Pipeline/data/raw/static/`, so `--download` fetches them again; the
  311 ingest tasks do the same in `Data-Pipeline/data/raw/311/`.
- A task that fails for good writes `ALERT <dag>.<task> failed in run <id>
  (try <n>): <error>` to its own log (`Data-Pipeline/scripts/alerts.py`), and
  posts the same line to Slack when a webhook is set (below). The callback
  runs once, after the last try, so one failed task is one alert.

### Pipeline alerts (Slack)

Failure alerts go to Slack through an incoming webhook (#34). The URL is the
credential: anyone who has it can post to the channel, so it lives only in the
gitignored `.env` locally, never in chat, a ticket or the repo. On airflow-vm
it is the Secret Manager secret `slack-alert-webhook`, which the startup script
writes into `.env` at boot ([Airflow on the VM](airflow-vm.md#airflow-on-the-vm), "Secrets on the VM"). Without
it, alerts stay in the task log and runs are unaffected. Before an alert is
logged or posted, any API key from `.env`, the webhook, and the Airflow secrets
(the connection URL with the database password, the Fernet key, the JWT secret
and the API secret key) that appear in it, as typed or URL-encoded, are replaced
by their names, for example `key=<CENSUS_API_KEY>`.

Set it up once (the webhook's owner; the team only needs to join the channel):

1. In Slack, create an app for the workspace (api.slack.com/apps, "From
   scratch"), turn on **Incoming Webhooks**, and add a webhook to the alert
   channel. Invite the team to that channel.
2. Copy the webhook URL and put it in `.env` as one line:
   `SLACK_ALERT_WEBHOOK=https://hooks.slack.com/services/...`
3. Recreate the stack so the containers see it: `docker compose up -d --wait`.
4. Send a test alert:

   ```bash
   docker compose exec airflow-scheduler python /opt/airflow/repo/Data-Pipeline/scripts/alerts.py --test
   ```

   It logs `ALERT test alert ...` and `alert sent to Slack`, and the message
   appears in the channel.

To check the whole path, inject a bad file and run a slice: drop a required
column (for example `open_dt`) from `Data-Pipeline/data/raw/311/2025.csv`,
then trigger `daily_pipeline` with `{"start": "2025-01-01", "end":
"2025-01-31"}`. `validate_raw` fails with `ValidationFailed`, the tasks after
it are `upstream_failed`, and the run sends exactly one alert, from
`validate_raw`, starting with `raw 2025.csv header:
expect_column_to_exist(open_dt)`. Restore the file afterwards (re-download, or
`cd Data-Pipeline && dvc pull`, #18).

- **`... is not set (or not a Slack webhook)`.** The variable is empty in the
  container, or does not start with `https://hooks.slack.com/`. Check `.env`,
  then recreate the stack.
- **`Slack refused the alert: HTTP 403` or `404`.** The webhook was revoked or
  mistyped. Create a new one and replace the line in `.env`.
- **`could not send the failure alert: ...` in a task log.** Slack could not
  be reached; the task's own result is unchanged, and the alert is still in
  the log line above it.

### Data validation (Great Expectations)

`validate_raw` runs before parsing and `validate_processed` after the
processing steps (#17). Both run `Data-Pipeline/scripts/validate_data.py`
with the bounds in `Data-Pipeline/config/validation_bounds.csv`; change a
bound there in a reviewed PR, not in the code. Usage analytics are switched
off (`GX_ANALYTICS_ENABLED=False`).

- **Raw:** each legacy yearly file in the run's range, one at a time, and the
  new-system export: the parsers' required columns and coordinates, case ids
  present and unique, open times that parse, no non-zero offset on
  new-system times (`new_311.has_other_offset`, ADR-020), the median open
  hour (catches a switch to real UTC), the row count against
  `published_311_counts.csv` (legacy years and the new-system export), and
  coordinates inside Boston.
- **Processed:** `311_combined.parquet` and `311_located.parquet`: expected
  columns, unique case ids, known `source_system`, `storm_group`, `match`,
  `location` and `unit` values, open times from 2015-01-01 to the run date,
  the median open hour per system, the same row count in both tables, and the
  share of requests placed in every year.

Checks are blocking or warnings. A failed blocking check fails the task, so
nothing after it runs. A warning is printed (`WARNING <table>: <check>`) and
kept in the JSON, and the run goes on, because the parsers already handle
it: an optional column missing (anything in `KEEP_COLUMNS` outside the
parsers' `REQUIRED_COLUMNS` and the coordinates; the parsers fill it with
blanks), or a few missing or repeated case ids (the parsers drop and count
them). More than `case_id_ok_min` (0.1%) of ids missing or repeated blocks.
`placed_per_year_min` leaves out years with fewer than
`placed_min_year_rows` rows, so early January does not fail on a few rows.

A failed blocking check fails the task. The task log ends
with `ValidationFailed: <n> <stage> checks failed: <table>: <check>(<column>)
observed <value>`, and every result is in
`Data-Pipeline/data/interim/validation/raw.json` or `processed.json` (for a
slice, under its folder in `Data-Pipeline/data/slices/`). To check by hand:

```bash
python Data-Pipeline/scripts/validate_data.py --stage raw
python Data-Pipeline/scripts/validate_data.py --stage processed
```

What to do when one fails:

- **`expect_column_to_exist` on a header.** The city renamed or dropped a
  required column (as a warning: an optional one). Check the published file
  before changing any parser.
- **`expect_column_median_to_be_between(open_hour)` or `offset_ok`.** The
  new-system clock may have changed. Rerun `map_311.check_clock` (it runs in
  `combine_311`) and read ADR-020 before changing `new_311.CLOCK`.
- **`expect_table_row_count_to_be_between` on a legacy file.** The download
  is truncated or the city revised the file. Download it again, and update
  `published_311_counts.csv` in a PR only if the city's count changed.
- **`placed_share` or `in_boston`.** Coordinates went missing or were swapped
  for many rows; look at the year in the JSON before rerunning.

- **`ingest_static_layers` fails with `No module named 'geopandas'`.** The
  containers run an image built before the geo packages were added (ADR-022).
  Rebuild with `docker compose up -d --build --wait`.
- **Linux: "Permission denied" in `Data-Pipeline/data`.** The stack ran
  without `AIRFLOW_UID`, so `airflow-init` gave the folder to uid 50000. Set
  `AIRFLOW_UID` (Start and check), then take it back:
  `sudo chown -R "$(id -u):$(id -g)" Data-Pipeline/data`.

### Stop and reset

```bash
docker compose down      # keeps the postgres-db-volume (run history)
docker compose down -v   # deletes it (full reset)
```

The containers restart whenever Docker starts until `docker compose down`.
`down -v` deletes the database volume only; task logs in `Data-Pipeline/logs/`
are host files and stay.

On Linux, if the stack ever ran without `AIRFLOW_UID`, those log files belong
to uid 50000 and deleting them fails with "Permission denied". Take them back:

```bash
sudo chown -R "$(id -u):$(id -g)" Data-Pipeline/logs
```

### Overrides and secrets

`.env` is for local development only. macOS and Windows need none; Linux
needs `AIRFLOW_UID` (above). Other local overrides use the names in
`.env.example`. Postgres and the admin user keep their first password until
`docker compose down -v`.

On the VM nobody edits `.env`: the startup script renders it whole from Secret
Manager on every boot, and none of the compose dev defaults apply there
([Airflow on the VM](airflow-vm.md#airflow-on-the-vm), "Secrets on the VM"; ADR-034). On any machine each
Airflow secret must be identical in every container; the shared environment
block in `docker-compose.yaml` passes one value to all of them.

### API keys in .env

Pipeline tasks read `NOAA_CDO_TOKEN`, `CENSUS_API_KEY` and `NWS_USER_AGENT`
from the environment (docs/data-access.md). Locally they come from `.env`.
This section is for a laptop; on airflow-vm the startup script writes them at boot ([Airflow on the VM](airflow-vm.md#airflow-on-the-vm), "Secrets on the VM").
A team member fills them from Secret Manager (needs `gcloud auth login`; the
command names project 1, so another default gcloud project does not matter).
Run it in the repo root. It replaces any existing lines for the three keys,
keeps the rest of `.env`, and makes the file readable only by you (writing
`.env.tmp` and moving it resets the permissions):

```bash
touch .env && grep -vE "^(NOAA_CDO_TOKEN|CENSUS_API_KEY|NWS_USER_AGENT)=" .env > .env.tmp; mv .env.tmp .env
for s in noaa-cdo-token census-api-key nws-user-agent; do
  printf "%s='%s'\n" "$(echo "$s" | tr a-z- A-Z_)" "$(gcloud secrets versions access latest --secret="$s" --project=boston-resilience-twin)" >> .env
done
chmod 600 .env
docker compose up -d --wait
```

The values never print to the terminal. Do not `cat .env` in a shared
screen. To check that the containers see each key without printing it:

```bash
docker compose exec airflow-scheduler sh -c 'for k in NOAA_CDO_TOKEN CENSUS_API_KEY NWS_USER_AGENT; do [ -n "$(printenv $k)" ] && echo "$k set" || echo "$k empty"; done'
```

A secret slot with no version yet (for example `nws-user-agent` before its
value is added) writes an empty value and gcloud prints `NOT_FOUND`; the task
that needs it then fails naming the key. On Linux, write `AIRFLOW_UID` first:
the README's `echo "AIRFLOW_UID=$(id -u)" > .env` overwrites the file.

### Troubleshooting

- **Docker Desktop quits a few seconds after it starts (Windows).** Podman
  Desktop also claims the `\\.\pipe\docker_engine` pipe, and Docker Desktop
  crashes when the pipe is taken. Quit Podman Desktop (system tray), then
  start Docker Desktop. Turn off Podman Desktop's start-on-login to keep it
  from happening after a reboot.
- **Every compose command fails with "unexpected character" in `.env`.** The
  file was written as UTF-16 by Windows PowerShell 5.1 `>` or `Out-File`.
  Recreate it with `Copy-Item .env.example .env` or an editor saving UTF-8.
- **Port 8080 is busy.** Set `AIRFLOW_HOST_PORT` in `.env`.
- **"Permission denied" on `Data-Pipeline/logs` (Linux).** The stack ran
  without `AIRFLOW_UID`. Run the `sudo chown` under Stop and reset, then
  write `.env` before the next start.
- **A DAG does not show up.** Run `airflow dags list-import-errors` (above).
  New files are picked up within 30 seconds. A new component also needs a
  volume line for its `dags/` folder in `docker-compose.yaml`, mounted at
  `/opt/airflow/dags/<component>` in snake_case (ADR-017); without it, Airflow
  never sees the folder.
- **A DAG task fails with `ModuleNotFoundError` after a pull.** The image is
  stale: someone added a package to `Data-Pipeline/requirements.txt` and your
  containers still run the image built before it. Rebuild with
  `docker compose up -d --build --wait`.
- **DAGs still load from the old path after a pull.** A running stack keeps
  its old mounts until its containers are recreated. After pulling a change
  to `docker-compose.yaml`, such as the ADR-017 DAG mount, run
  `docker compose down`, then `docker compose up -d --build --wait`.
