# Runbook

Operational steps for the Boston Resilience Twin. Update this file in the PR
that changes an operational step.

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
  `Data-Pipeline/data/raw/311/` on their schedule, for any range (see "311
  ingestion" below).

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
  Windows laptop, 12 s for all 13 files.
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
writes into `.env` at boot ("Airflow on the VM", "Secrets on the VM"). Without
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
("Airflow on the VM", "Secrets on the VM"; ADR-034). On any machine each
Airflow secret must be identical in every container; the shared environment
block in `docker-compose.yaml` passes one value to all of them.

### API keys in .env

Pipeline tasks read `NOAA_CDO_TOKEN`, `CENSUS_API_KEY` and `NWS_USER_AGENT`
from the environment (docs/data-access.md). Locally they come from `.env`.
This section is for a laptop; on airflow-vm the startup script writes them at boot ("Airflow on the VM", "Secrets on the VM").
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

## Tests

One command runs the full suite (#38). It needs Docker only:

```bash
docker compose run --rm --build test
```

It builds `brt-airflow:local` from `airflow.Dockerfile` (cached after the first
build, so `--build` costs seconds unless `Data-Pipeline/requirements.txt`
changed), then runs `Data-Pipeline/tests/run_tests.sh` in it:

1. prints the Python and Airflow versions and stops unless Python is 3.12 (ADR-013);
2. runs every test in `Data-Pipeline/tests` and `Model-Development/tests`, the DAG
   tests included (`test_daily_pipeline.py` parses `Data-Pipeline/dags` with Airflow's
   DagBag);
3. prints the line coverage of each module in `Data-Pipeline/scripts/` and fails
   below the bar in `.coveragerc` (70 percent).

The `test` service in `docker-compose.yaml` starts nothing else and is not part
of `docker compose up`. It gets no `.env`, no keys, no database and no network,
mounts only what the tests read (read-only), and hides `Data-Pipeline/data`
behind an empty folder, so a run on a laptop sees what CI sees. It sets
`BRT_TEST_SERVICE=1`: there a DAG test fails instead of skipping when Airflow is
missing, and `test_test_service.py` checks that no key, `.env` or network
reached the container.

Arguments replace the full suite and go to pytest. `--no-cov` drops the coverage
report and bar, which a partial run would miss:

```bash
docker compose run --rm test Data-Pipeline/tests/test_dvc_push.py --no-cov   # one file
docker compose run --rm test -x -k dvc --no-cov                               # stop at the first failure
```

CI also runs the deployment contract tests (#159) in their own step after the
full suite: `docker compose run --rm test docs/contracts/tests --no-cov`. They check the contract schemas, fixtures and
cross-field rules and that the fixtures are in line with `docs/contracts/tools/build_fixtures.py`
(see [docs/contracts/README.md](contracts/README.md)).

- **`ADR-013 pins Python 3.12, but this is 3.x`.** The script ran outside the
  image, for example `bash Data-Pipeline/tests/run_tests.sh` on the host. Use
  the compose command.
- **`Required test coverage of 70% not reached`.** New code lacks tests. The
  report lists each module's missing lines; add tests rather than lowering the bar.
- **`Read-only file system`.** A test wrote into the repo; write to pytest's
  `tmp_path` instead.
- **Linux: `Permission denied` on a mounted file.** The container runs as
  `AIRFLOW_UID` (README, Linux setup), which must be able to read the checkout.
- **On the host,** `python -m pytest Data-Pipeline/tests` still runs with
  Python 3.12 (README, "Tests"), but the DAG tests skip there: Airflow comes
  only with the image.

## CI

`.github/workflows/ci.yml` runs on every pull request and every push to
main: check Python is 3.12, `ruff check .` (errors only, rules in
`ruff.toml`), then the test command `docker compose run --rm --build test`
("Tests" above). So CI runs the DAG tests in the Airflow image and fails below
the coverage bar; a second step, `Contract tests (#159)`, runs the contract tests
(see "Tests" above). It uses no secrets, the test container has no network, and
`Data-Pipeline/tests/conftest.py` blocks network access in every test, so a
test that calls a live API or Cloud Storage fails with `NetworkBlocked`.
The job is cancelled after 15 minutes: on a fresh runner the image is built
from scratch, which takes a few minutes before the tests start.

Run the same checks locally before pushing:

```bash
ruff check .
docker compose run --rm --build test
```

**Jobs and the aggregator (ADR-037, #159).** `ci.yml` has these jobs, all started
together:

| Job id | Name | What it runs |
|---|---|---|
| `lint-and-test` | `Lint and test (Python 3.12)` | The steps above (the required check today) |
| `component-template` | `Component template` | `.github/workflows/component-ci.yml` on `.github/component-template`, which proves the component pattern on every pull request |
| `serving` | `Serving` | `.github/workflows/component-ci.yml` on `Serving` (build context: the repository root), with `cov_source: serving /app/scripts` |
| `monitoring` | `Monitoring` | `component-ci.yml` on `Monitoring/` (#163): the monitor workflow's dispatch rule, stubs and Slack message |
| `ci` | `ci` | Always runs, after the others; fails unless every job in its `needs` succeeded |

Each component has its own image (a Dockerfile with a `runtime` and a `test` stage), its
own job and its own coverage bar: `component-ci.yml` builds the component's `test`
target with the component folder as the build context and runs
`python -m pytest tests --cov=<cov_source> --cov-fail-under=70` in it with no
network. The 70 is written in that file and is not an input.

**Add a component.** Copy `.github/component-template` (its README lists what to
rename), then add a caller job to `ci.yml` and the job id to `needs` of `ci`:

```yaml
  serving:
    name: Serving
    uses: ./.github/workflows/component-ci.yml
    with:
      component: Serving
      context: .
      cov_source: serving /app/scripts

  ci:
    needs: [lint-and-test, component-template, serving]
```

`Model-Development/tests/test_ci_workflows.py` fails when a job is missing from
`needs`, a caller omits `component` or `cov_source`, or `component-ci.yml` loses its
bar, `--network none`, or gains a cloud token permission.

**Run a component's tests locally.** The two commands CI runs, from the repo
root (Docker only), shown for the template:

```bash
docker build --target test -f .github/component-template/Dockerfile -t component-template:test .github/component-template
docker run --rm --network none component-template:test python -m pytest tests --cov=component_template --cov-fail-under=70 --cov-report=term-missing
```

For another component, replace the folder, the tag and the `--cov` package. The second
command exits non-zero below 70 percent.

**Making the check required (repo admin, once).** After the workflow has run
once on a pull request, open Settings, Branches, the rule for `main`, tick
"Require status checks to pass before merging", search for
`Lint and test (Python 3.12)`, add it, and save. Once the `ci` aggregator is on
`main`, require `ci` instead and remove `Lint and test (Python 3.12)`, so a new
component's job is covered without another settings change. If the job name in
`ci.yml` ever changes, update the required check too, or every pull request
waits for a check that never reports.

- **`NetworkBlocked: test tried to look up ...` or `... tried to connect to ...`.**
  The test reaches the internet; a request by host name usually fails at the
  lookup. Connections to `127.0.0.1` and `::1` are allowed. Save a small
  response under the test's fixtures, or patch in a
  fake (see `test_pipeline_steps.py`, which replaces `static_layers.download`),
  instead of calling the API.
- **Lint fails with `F401` (unused import) or `F841` (unused variable).**
  Remove it, or run `ruff check --fix .`.
- **`Check Python is 3.12` fails.** `.python-version` changed; ADR-013 pins 3.12.

## Surge baseline re-check (ADR-005)

ADR-005 builds surge baselines from the same weeks of the previous 3 years,
both 311 systems combined. Rerun the check when any of these happens:

- the first new-system snow of 25 mm or more at Logan;
- a `docs/data/category-map.csv` PR that touches a storm group;
- the live quiet-day surge rate stays above the replay maximum for 30 days.

```bash
python Data-Pipeline/scripts/legacy_311.py
python Data-Pipeline/scripts/new_311.py
python Data-Pipeline/scripts/map_311.py --change-points Data-Pipeline/data/interim/change-points.csv
python Data-Pipeline/scripts/live_baselines.py --change-points Data-Pipeline/data/interim/change-points.csv
```

`map_311.py` writes the switch dates to the gitignored data folder here and
`live_baselines.py` reads them from there, so the committed
`docs/data/change-points.csv` only changes in a reviewed PR.
For snow, compare snow-day counts with the legacy range and look for
unmapped or non-snow categories that jump on snow days; open a category-map
PR if so, and update ADR-005.

## After-switch policy (ADR-021)

`map_311.py` flags legacy requests opened on or after their category's
first new-system day (`after_switch`). ADR-021 keeps them. The setting is
`after_switch_policy` in `Data-Pipeline/config/processing.csv`: `keep`
(default), `drop`, or `exclude_from_baselines` (counted on their day, left
out of baselines). Change it only in a reviewed PR that updates ADR-021,
regenerates counts and labels, and reports the change in totals.

Rerun the check after a new 311 export, after a category-map PR, and at the
first snow of the winter:

```bash
python Data-Pipeline/scripts/legacy_311.py
python Data-Pipeline/scripts/new_311.py
python Data-Pipeline/scripts/map_311.py --change-points Data-Pipeline/data/interim/change-points.csv
python Data-Pipeline/scripts/static_layers.py --download --manifest Data-Pipeline/data/interim/static-layers.csv
python Data-Pipeline/scripts/after_switch.py
```

The `--manifest` path keeps the committed `docs/data/static-layers.csv` as
it is. `after_switch.py` takes about 1.5 minutes and writes no files. Look
for a window where both systems logged many rows and the ratio under keep is
well above 1 (requests entered twice), and in winter for Snow Plowing rows
flagged `after_switch`.

## Weather and tide downloads

Four `daily_pipeline` tasks keep the raw weather and tide history (#7). They
are `ingest_*` tasks, so they retry twice on a network error; a missing key
fails at once, naming it.

| Task | Script | Source | Stored under `Data-Pipeline/data/raw/` | Key |
|---|---|---|---|---|
| `ingest_noaa_logan` | `noaa_logan.py` | NOAA CDO API v2, GHCN-D Logan (USW00014739), daily from 2015 | `weather/noaa_logan/<year>.json` | `NOAA_CDO_TOKEN` |
| `ingest_tides` | `tides.py` | CO-OPS Boston gauge 8443970, hourly observed and predicted from 2015, metres above MLLW, GMT | `tides/observed/` and `tides/predicted/`, `<year>-H1.json` and `-H2.json` | none |
| `ingest_nws_forecasts` | `nws.py forecasts` | NWS gridpoint data, office BOX at City Hall | `weather/nws_forecasts/<UTC date>/<updateTime>.json` | `NWS_USER_AGENT` |
| `ingest_nws_alerts` | `nws.py alerts` | NWS active alerts, zone MAZ015 and county MAC025 | `weather/nws_alerts/<UTC date>/<updated>.json` | `NWS_USER_AGENT` |

Files are stored exactly as the source returned them (NOAA's pages are joined
into one file per year, values unchanged). Reruns are safe:

- **History (NOAA, tides).** A `_manifest.json` records each file's period,
  download time and SHA-256. It lives in `Data-Pipeline/data/state/`
  (`state/weather/noaa_logan/`, `state/tides/observed/` and `/predicted/`),
  not in `raw/`: it changes every run, so a run with nothing new leaves `raw/`
  byte for byte as it was and DVC records no new version. A period is final once it was downloaded
  long enough after it ended for the source to stop revising it: NOAA 30 days,
  tide observations 45 days (verified data lags about a month), predictions at
  once. A final file is never fetched again; any other is fetched whole and
  replaces its file only after its checks pass, so a failed run keeps the old
  file. CO-OPS takes at most 365 days per request, hence the half-years.
- **Snapshots (NWS).** NWS keeps no archive, so each run saves what is current,
  named by NWS's own issue time. A rerun with nothing new writes nothing.

Run one task, or a script directly from the repo root:

```bash
docker compose exec airflow-scheduler airflow tasks test daily_pipeline ingest_tides
python Data-Pipeline/scripts/tides.py
python Data-Pipeline/scripts/noaa_logan.py     # needs NOAA_CDO_TOKEN
python Data-Pipeline/scripts/nws.py forecasts  # needs NWS_USER_AGENT
```

The first tide run fetches 48 half-years (about 30 s); after that a run
fetches only the current half-years.

Logan reports no snow depth (`SNWD`) from 2015 on, although the station has
it in older years, so those files hold seven of the eight elements. Peak gust
(`WSF5`) misses 8 days in 2015 to 2023, the gap ADR-003 counts.

- **`<task> cannot start: NOAA_CDO_TOKEN not set` (or `NWS_USER_AGENT`).** The
  key is empty in the container. Fill `.env` ("API keys in .env"), then
  `docker compose up -d --wait`.
- **NOAA `HTTP 400 ... Token parameter is required` or `not valid`.** The
  token is missing or wrong; check it with docs/data-access.md.
- **NOAA `HTTP 429` or `HTTP 503`.** CDO's rate limit or an outage; the task
  retries, and allows 10,000 requests a day per token.
- **NWS `HTTP 403`.** The user agent is empty or not accepted.
- **`... has no data for a ... long over`.** A finished period came back empty,
  which a source should never do; the run stops instead of storing nothing.
  Check the source's status page and rerun later.
- **`_manifest.json is not valid JSON`.** Fix it, or delete it (under
  `Data-Pipeline/data/state/`): the source is then fetched again from 2015,
  replacing files only where they changed.

## Static layers

`Data-Pipeline/config/static_layers.csv` lists each static layer: file name, source URL, publisher, vintage, license, and the key column that must be present, unique and non-blank. To add or replace a layer, change a row there in a reviewed PR.

```bash
python Data-Pipeline/scripts/static_layers.py --download   # fresh clone: fetch missing files, then load
python Data-Pipeline/scripts/static_layers.py              # files already in Data-Pipeline/data/raw/static/
python Data-Pipeline/scripts/static_layers.py --refresh    # fetch every file again (source updated)
```

Raw files go to `Data-Pipeline/data/raw/static/` and the loaded layers to `Data-Pipeline/data/interim/static/` (vectors as GeoParquet in EPSG:4326), both gitignored. The run rewrites `docs/data/static-layers.csv` with the source CRS, row count, retrieval date and SHA-256 of each file; commit it with the change. A changed hash after `--refresh` means the city published a new version, so check the row counts before using it. The run stops on a missing, empty or unreadable file, a missing or duplicate key, or a layer that falls outside Boston after reprojection (usually a wrong CRS).

## Weather download (Open-Meteo, issue #8)

`Data-Pipeline/scripts/open_meteo.py` downloads hourly Open-Meteo weather at Boston Logan for each set in `Data-Pipeline/config/open_meteo.csv`. What each set is, and which one validation and test may use: the table in [docs/data/README.md](data/README.md#open-meteo-weather). To change a model, start date, value or the place, change the config in a reviewed PR. Set c (day-before forecasts) starts 2024-01-21, GFS's first full day of day-before values, and has no rain or snowfall before early December 2024 (README table).

```bash
python Data-Pipeline/scripts/open_meteo.py --dry-run                              # what a run would download; writes nothing
python Data-Pipeline/scripts/open_meteo.py                                        # download what is missing or newly finished
python Data-Pipeline/scripts/open_meteo.py --only first_hours_ecmwf_ifs --force   # download one set again, every year
```

What a run does, for each set:
1. Finds the last day to store. `end = yesterday`: yesterday in UTC, so no hour after the download is stored. `end = latest_values` (ERA5, about 5 days behind): one small request finds the last full day with values.
2. Splits the dates into calendar years. A year already stored through that day is skipped without a request. For `end = yesterday`, a year counts as stored only once its last day has every hour of every value that has data. A last day with gaps, for example a 31 December downloaded before Open-Meteo had its evening hours, is never taken as complete. It is fetched again on every run for 7 days after that day, then once a week until the gaps are filled. Until then its manifest entry has `final_day_complete: false`, the values with gaps (`final_day_gaps`) and the date of the last check (`final_day_checked`), `docs/data/open-meteo.csv` shows the missing hours, and a run that skips it prints `last day still has gaps in [...], next check on or after <date>`. A check that brings nothing new rewrites no year file. A value with no data at all (showers in ECMWF IFS before 2025) stays missing and is not a gap.
3. Downloads each other year whole and checks the answer: not empty, valid JSON, no Open-Meteo error, in UTC, every hour and value present, numbers only, grid point within 0.5 degrees of Logan. Only then does it replace the year file, and only if its bytes changed. A failed check keeps the stored file, logs the year as `failed`, and the run exits with code 1.
4. Updates the set's `_manifest.json` (download time, start date, last hour stored, grid point, hours with data per value, whether the last day is complete) and adds a line to `_runs.jsonl`, both under `Data-Pipeline/data/state/open_meteo/<set>/`.
5. After a run with no failure, writes `docs/data/open-meteo.csv` with the attribution, coverage, download time and SHA-256 of every file, and only if its content changed. With `--only`, the other sets keep their rows as they are, and so does a set with no files on this machine. A run with a failure leaves the file alone. Commit it with the change; a DAG run should write it under `Data-Pipeline/data/` with `--attribution`, and the `ingest_open_meteo` task does: `Data-Pipeline/data/state/open_meteo/open-meteo.csv` (docs/data is read-only in the containers).

Output: `Data-Pipeline/data/raw/open_meteo/<set>/<year>.json` (the downloads, nothing else) and `Data-Pipeline/data/state/open_meteo/<set>/` (`_manifest.json`, `_runs.jsonl`), gitignored and local only. A rerun with nothing new rewrites no year file and no attribution row. Nothing is uploaded; raw data reaches Cloud Storage only through DVC (#18, #19). No API key is needed.

Rate limits: the free API allows 600 calls a minute and 10,000 a day, and a request counts as one call per 2 weeks of data for up to 10 values. A year of one set is about 26 calls, about 31 for set c, which asks for 12 values. The first full downloads were 13 requests for sets a and b (about 300 calls) and 3 requests for set c (about 85 calls), 5 seconds apart (`--pause`). A daily rerun sends 1 to 4 requests: the ERA5 check and the latest year of each set that has new days, plus one for each year whose incomplete last day is due for a check (step 2). HTTP 429 stops the run at once: the remaining years and sets are listed as not tried and nothing more is requested. A temporary server error (HTTP 5xx) is tried again after 10 and 30 seconds.

Run it after about 01:00 UTC, when the model run that covers yesterday's last hours has been published (4 to 6 hours after it starts). An earlier run is still valid, and the next day's run replaces that year whole.

Moving files from the old layout (once). Before the #8 review, each set's `_manifest.json` and `_runs.jsonl` sat in its raw folder. Move them from the repo root before the next run; the year files stay where they are and nothing is downloaded again:
```
mkdir -p Data-Pipeline/data/state/open_meteo/history_era5 Data-Pipeline/data/state/open_meteo/first_hours_ecmwf_ifs Data-Pipeline/data/state/open_meteo/day_before_ncep_gfs_global
mv -n Data-Pipeline/data/raw/open_meteo/history_era5/_manifest.json Data-Pipeline/data/raw/open_meteo/history_era5/_runs.jsonl Data-Pipeline/data/state/open_meteo/history_era5/
mv -n Data-Pipeline/data/raw/open_meteo/first_hours_ecmwf_ifs/_manifest.json Data-Pipeline/data/raw/open_meteo/first_hours_ecmwf_ifs/_runs.jsonl Data-Pipeline/data/state/open_meteo/first_hours_ecmwf_ifs/
mv -n Data-Pipeline/data/raw/open_meteo/day_before_ncep_gfs_global/_manifest.json Data-Pipeline/data/raw/open_meteo/day_before_ncep_gfs_global/_runs.jsonl Data-Pipeline/data/state/open_meteo/day_before_ncep_gfs_global/
ls -a Data-Pipeline/data/raw/open_meteo/*
```
`mv -n` never overwrites; `ls -a` should show only year files. Until the move, the script reads the old manifests in place, never changes them, and logs a warning. If a run already wrote a manifest under `state/`, the old one in the raw folder is out of date: delete it, and keep the old log as `_runs_before_move.jsonl` next to the new one.

When something goes wrong:
- A year shows `failed`: the reason is in the output and in `_runs.jsonl` under `Data-Pipeline/data/state/open_meteo/<set>/`. The stored file is unchanged; fix the cause and rerun.
- `its files were downloaded with other settings`: the config's model, place or values changed under an existing set name. Give the set a new name (a new folder), or rerun with `--force` to replace its files.
- `start moved from <old> to <new>`: the config's start date moved later under an existing set name. Give the set a new name, or rerun with `--force`, which drops the stored years before the new start (manifest entries and year files) and downloads the rest again. An earlier start just downloads the new years.
- `_manifest.json is not valid JSON`, or `entry '<year>.json' lacks ...` (or another entry problem): the manifest under `Data-Pipeline/data/state/open_meteo/<set>/` is broken. Fix the entry, or delete the entry or the whole manifest; the next run downloads those years again.
- `no full day with values in the 14 days up to ...`: ERA5 is late or the API is down. Try again later.
- HTTP 429: the run stopped at once. Wait an hour and rerun; finished years are not downloaded again.
- `docs/data/open-meteo.csv not written`: the run had a failure (fix it and rerun), or the file lost its attribution columns (restore it from git).

## Spatial join (311 requests to tracts and neighborhoods)

`spatial_join.py` places every request in `311_combined.parquet` by its coordinates, in a 2020 tract and the ADR-004 neighborhood that holds it, and writes `Data-Pipeline/data/interim/311_located.parquet`. It needs the static layers loaded first.

```bash
python Data-Pipeline/scripts/spatial_join.py
```

The run adds `geoid20`, `unit` (the neighborhood a request is counted in) and `location`, and prints the share with no unit by year and system. `location` is `placed` or the reason there is no unit: `no_coordinates` (missing or not a number), `placeholder` (a default point listed in `Data-Pipeline/config/placeholder_locations.csv`, matched within about a metre), `outside_boston` (no 2020 tract) or `no_neighborhood` (tract 9815.02, which the city leaves out of every neighborhood). A latitude and longitude entered the wrong way round are swapped back and counted. If a new default point turns up (one spot holding thousands of requests with no neighborhood), add it to the placeholder file in a reviewed PR.

## Daily counts

`daily_counts.py` turns `311_located.parquet` into the table labels are built from (ADR-004): one row per unit, day and storm group, every day present and zero-filled, in `Data-Pipeline/data/processed/daily_counts.parquet`.

```bash
python Data-Pipeline/scripts/daily_counts.py                                     # 2015-01-01 to the last full day of both systems
python Data-Pipeline/scripts/daily_counts.py --start 2025-01-01 --end 2025-12-31 # one year
```

`requests` counts every request kept under `after_switch_policy` (ADR-021); `baseline_requests` counts the ones baselines may use, which under `keep` is the same number. The run prints each step from the combined table to the counted total (unmapped, not storm-related, after_switch, each no-location reason, no date, outside the range) and stops if the counts do not add up to the total.

## Surge labels and features (#16)

Three scripts, each a `daily_pipeline` task (`ingest_alert_history`, `surge_labels`, `feature_table`):

```bash
python Data-Pipeline/scripts/alert_history.py --download   # NWS alert history (ADR-014 A+): pull every year not yet final, then prepare
python Data-Pipeline/scripts/surge_labels.py --grid        # labels under the chosen rule, plus the surge rate of every rule
python Data-Pipeline/scripts/feature_table.py              # features per unit and day, without weather and tides
python Data-Pipeline/scripts/feature_table.py --noaa-dir Data-Pipeline/data/raw/weather/noaa_logan \
  --forecast-dir Data-Pipeline/data/raw/open_meteo/day_before_ncep_gfs_global \
  --tides-dir Data-Pipeline/data/raw/tides/predicted       # with weather and tides, as the feature_table task runs it
```

**Alert history.** `alert_history.py` pulls the Iowa Environmental Mesonet bulk VTEC download for NWS office BOX one year at a time into `Data-Pipeline/data/raw/nws_alerts/box_<year>.csv`, as published. IEM files an alert under the year it starts, so from 15 December the next year is pulled too. A year is final once it was pulled at least 14 days after it ended, because alerts that start late in December are still cancelled or upgraded in January; until then every `--download` pulls it again, and `--refresh` pulls every year. `_downloads.json` in `Data-Pipeline/data/state/nws_alerts/` (`--state-dir`) records when each year was pulled, so `raw/nws_alerts/` holds the IEM files and nothing else, as with #7 and #8; a pull that brings the same bytes leaves the stored file as it was. The first `--download` after the A+ change pulls every year once. A pull without IEM's columns (an error page) never replaces a stored year. `--download` also fetches the first bulletin of each Boston alert from IEM's text service into `Data-Pipeline/data/raw/nws_alerts/bulletins/<product_id>.txt` (#107), one request at a time with a 0.5 s pause: about 20 minutes for the 1,134 bulletins of 2015 to 2026 on a first run, then only new ones, since a stored bulletin never changes. An answer without a VTEC string (an error page) is never stored. Without `--download`, a missing bulletin stops the run and names the file. It writes `Data-Pipeline/data/interim/nws_alerts.parquet`: one row per area and first bulletin for zone MAZ015 and county MAC025, with the first bulletin (`utc_prodissue`), the first-announced begin (`first_begin_utc`, from the alert's VTEC string in that bulletin's segment for Boston), the first-announced end (`utc_init_expire`) and `ended_early_utc`, the time IEM records a cancellation or upgrade (status CAN or UPG with `utc_expire` equal to `utc_updated`). The other last-state fields are dropped, so no feature can use them (ADR-014, Option A+). The run prints alerts per year and area, to compare with ADR-014, how many alerts ended early, a warning for any CAN or UPG row that fails the check, and any alert type missing from `docs/data/alert-map.csv`; add a row for it in a reviewed PR.

**Evening freshness check (not built yet).** In the evening run, after 18:00 and after #7's `ingest_nws_alerts` has saved a snapshot, `alert_history.py --download --check-nws Data-Pipeline/data/raw/weather/nws_alerts --settings Data-Pipeline/config/labels_features.csv` stops with `FreshnessError` before writing when the IEM pull or the newest snapshot is older than the cutoff, or when a Boston alert message the NWS sent before 18:00 (or its cancellation or upgrade) is not in the pull yet. The task retries on its own; if it keeps failing, check https://mesonet.agron.iastate.edu and run the task again later. Never build the features without the check: a missing alert would count as zero. It logs how many minutes IEM's newest update is older than the pull, the most IEM can have lagged. The daily DAG does not run the check yet: the evening schedule and the check are planned for the Deployment milestone, and the snapshots come from #7.

**Labels.** `surge_labels.py` compares each storm group's requests with its ADR-005 baseline (built from `baseline_requests`) under the rule marked `chosen` in `Data-Pipeline/config/surge_rules.csv`. A cell is a surge when any group in `label_groups` (`Data-Pipeline/config/labels_features.csv`) surges (ADR-004). With fewer than 20 history days there is no label: `surge` is blank, not false, so labels start on 2016-01-06. ADR-027 froze the rule (`sd_k2_m5`) and the label groups (`snow_ice;tree`, flooding out), so changing either takes a new ADR first, then a reviewed PR that marks another row `chosen` or edits `label_groups`.

**Features.** `feature_table.py` writes `Data-Pipeline/data/processed/features.parquet`, one row per unit and day: 311 lags up to day D minus `feature_min_lag_days`; NWS alerts first sent before `forecast_cutoff_local` (18:00 Boston time) the evening before D that as first announced begin before D ends and end after D begins (#107), and that were not cancelled or upgraded before that cutoff, one count per alert even when it covers both zone and county; calendar fields; static attributes from `Data-Pipeline/data/interim/static/`. With `--noaa-dir` and `--forecast-dir` it adds weather: Logan's observed values of day D up to 2023-12-31, and after that the GFS day-before forecasts known at the cutoff (ADR-003), with `wx_source` saying which. With `--tides-dir` it adds the highest predicted water level of the Boston day. Missing weather and tide values stay blank, and the run prints how many forecast days are missing. If this year's NOAA or GFS file or this half-year's tide file is not stored yet, its days stay blank and the task log has a warning naming the file and the features left blank; a missing earlier file stops the task. It stops if a row uses a later 311 day, a 311 feature differs from the counts read by date, a cutoff is not before D, a row after 2023 has observed weather of its own day or a forecast available only after the cutoff, or a day has no weather or tide row at all. `Data-Pipeline/config/feature_catalog.csv` lists every column and whether the model may use it. The `feature_table` task passes the three folders the ingest tasks fill and stops before it runs, naming the folder, if one is missing (for example when `ingest_noaa_logan` has never run because `NOAA_CDO_TOKEN` is not set). A GFS value counts as available 7 hours after its run started (`forecast_issue_margin_hours`), so day D takes 1-day values only from runs up to 12 UTC on D-1 and 2-day values for its later hours; the evidence is in `docs/feature-table.md`.

**Slices.** A label needs the 3 years before its day and a feature the 28 days before, so in a slice both tasks read the full build's `Data-Pipeline/data/processed/daily_counts.parquet` and write only the slice's days. Run the full build once before a slice. If its counts end before the slice does, both tasks stop before writing and name the missing days (`daily counts cover ... have no counts`); run the full build again, then the slice.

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

## MLflow tracking server (#104)

The compose service `mlflow` keeps experiment runs: `ghcr.io/mlflow/mlflow:v3.17.2` with one worker, its store in `Model-Development/mlflow/` (gitignored). It is off by default: its profiles are `mlflow` and `smoke`, so a plain `docker compose up`, as on airflow-vm, never starts it (ADR-031). Nothing needs it: with `MLFLOW_TRACKING_URI` unset, runs go to the local store ("MLflow tracking (#107)" below). Run the commands from the repo root; they were checked on 2026-11-13 with Docker Compose v5.0.1.

- **Port.** The UI binds `127.0.0.1:5000` only (ADR-016). When 5000 is taken (macOS AirPlay Receiver, or another server), the start fails with `ports are not available: ... listen tcp4 127.0.0.1:5000: bind: address already in use`. Set `MLFLOW_HOST_PORT` in `.env` (for example `5050`), or before one command (`MLFLOW_HOST_PORT=5050 docker compose up -d --wait mlflow`), and use that port in place of 5000 below.
- **Start and check:**

  ```bash
  docker compose up -d --wait mlflow                    # mlflow only
  docker compose --profile mlflow up -d --build --wait  # or mlflow with the Airflow stack
  docker compose ps -a                                  # mlflow: Up (healthy), 127.0.0.1:5000->5000/tcp
  curl -fsS http://127.0.0.1:5000/health                # OK
  ```

  The UI is at http://127.0.0.1:5000.
- **Smoke check:**

  ```bash
  docker compose run --rm --build mlflow-smoke                                                 # from a container on the compose network
  MLFLOW_TRACKING_URI=http://127.0.0.1:5000 python Model-Development/scripts/mlflow_smoke.py   # the same from the host
  python Model-Development/scripts/mlflow_smoke.py --local-dir "$(mktemp -d)"                  # no server: a throwaway local store
  ```

  Each logs one run in the `smoke-test` experiment with a parameter, a metric and an artifact, reads the three back and prints `mlflow smoke OK` with where to see the run. It exits 1 when something did not read back or the server did not answer.
- **mlflow-smoke starts mlflow and leaves it running.** When mlflow is not running, `docker compose run mlflow-smoke` starts it first and waits until it is healthy. When the check ends, the smoke container is removed but mlflow keeps running, with about 355 MiB of its own memory under its 512 MiB limit, until `docker compose --profile mlflow down` (below). `docker stats` shows more, about 475 MiB after a first start, because it also counts file cache the kernel can reclaim.
- **Log runs to it.** On the host, `export MLFLOW_TRACKING_URI=http://127.0.0.1:5000` before `train.py` or `selection.py`; containers on the compose network use `http://mlflow:5000` (`.env.example`). When the server does not answer `/health`, a run stops within seconds and says to start the server or unset the variable. Unset, runs go back to the local store.
- **Where the runs are:** `Model-Development/mlflow/mlflow.db` (SQLite: experiments, runs, parameters and metrics) and `Model-Development/mlflow/artifacts/` (the files). Both stay when the container stops or is removed. Its `.gitkeep` keeps the folder in the checkout, so on Linux the folder is yours and not root's.
- **Stop:**

  ```bash
  docker compose --profile mlflow down   # mlflow, and the Airflow stack if it is up; the store and the Airflow database stay
  ```

  A plain `docker compose down` stops the Airflow stack but leaves mlflow running, and prints `Network boston-resilience-twin_default Resource is still in use` (Compose v5.0.1; #135 saw v5.5.1 remove it). `--profile mlflow` removes mlflow and the network too.
- **On airflow-vm** it is not started: ADR-031's memory budget reserves nothing for it (#61).
- **A 403 from the server** to a container, while `/health` answers, means the host name in its URL is not in the server's `--allowed-hosts` (`docker-compose.yaml`). Use `http://mlflow:5000`.

## Training interface (#106, ADR-027)

Every model trains and is scored through `Model-Development/scripts/train.py`, on the frozen labels (`sd_k2_m5`, snow_ice and tree) and the ADR-003 splits in `Model-Development/config/training.csv`. From the repo root, first get the two data files training reads (about 5 MB; a bare `dvc pull` fetches all of the pipeline's outputs, about 2.3 GB), then train:

```bash
dvc pull Data-Pipeline/data/processed/labels.parquet Data-Pipeline/data/processed/features.parquet
python Model-Development/scripts/train.py --model seasonal                          # about 8 s; prints the metrics
python Model-Development/scripts/train.py --model logreg                            # about 20 s; also prints the C it chose
python Model-Development/scripts/train.py --model xgboost                           # about 10 s; also prints the trees it chose
python Model-Development/scripts/train.py --model lightgbm                          # about 8 s; also prints the trees it chose
python Model-Development/scripts/model_params.py                                    # check the parameter files; print every value, tuned ones marked
python Model-Development/scripts/evaluate.py --run Model-Development/runs/<run id>   # recompute and check
python Model-Development/scripts/evaluate.py --run Model-Development/runs/<run id> --gates-block
```

- **Writes** `Model-Development/runs/<UTC time>-<model>/` (gitignored): `predictions.parquet` (the contract in `predictions.py`), `metrics.json` (per split), `validation_counts.json` (validation tp, fp and fn with the data version, for the gates) and `run.json` (threshold, data version, git commit, inputs, settings, row counts, and in `model_details` what a candidate chose on the inner folds).
- **The threshold** is picked on validation with the shared rule (highest F1, the higher one on a tie) and reused on test.
- **Days with no forecast are not scored** (#107 review).
  - Validation and test take their weather from the day-before forecast. A day of theirs missing any input in `forecast_inputs` (`training.csv`: the five `wx_` inputs) has no forecast, and the evening run could not forecast it either.
  - Its rows get no prediction, no metric and no say in the threshold. They stay in the table as labels, since the seasonal baseline reads them as history.
  - `train.py` prints them, for example `validation: 20 days not scored (480 rows, no day-before forecast), 2024-01-01 to 2024-01-20` on this data version. `run.json` counts them under `rows`.
- **Reading the metrics** (`metrics.json`, per split; #107):
  - F1, precision and recall depend on the threshold.
  - AUC, PR-AUC, log loss, Brier score and Brier skill do not, so they show ranking and probability quality apart from the threshold.
  - Read PR-AUC against `surge_rate`, since a random ranking scores about the surge rate, not 0.5.
  - Brier skill is 1 for a perfect forecast, 0 for always forecasting the split's surge rate, and below 0 for worse.
  - A value that cannot be computed is `null`, never 0, and the counts beside it show why.
- **Inner folds (#107).** A candidate picks its own settings on the train years only, never on 2024.
  - Each fold year in `inner_fold_years` (2019, 2022, 2023) is checked by a fit on every train day before it. The 2020 and 2021 rows are fit on, never checked on.
  - Logistic regression takes the C with the lowest mean log loss over the folds, then refits on every train day.
  - XGBoost and LightGBM each grow one model per fold a tree at a time and keep the tree count with the lowest mean log loss, stopping 100 trees after the best (`stopping_rounds`). The final model grows that many trees on every train day. If the search reaches `max_rounds` first, `train.py` says so: raise `max_rounds` in `model_params.yaml`.
  - 2024 then picks only the threshold and the winner.
- **A candidate run stops** on the scored rows in either of two cases. The message names the input; check that input's source in the feature table before anything else. The seasonal baseline reads no input and still runs.
  - An input never missing in train is missing on a scored validation or test row. No model has learned what a missing value means there: LightGBM would read it as 0, XGBoost would take a branch no row trained, and logistic regression would take the median with no flag. Fill the gap at its source. If those days have no forecast at all, name the input in `forecast_inputs`.
  - An input's missing share in validation or test is more than `missing_gap_max_points` (10) percentage points from train.
- **Settings** live in config files, never in code.
  - `training.csv` covers the split dates, the 2020 and 2021 weight, the inner fold years, the forecast inputs, the missing-share limit, the threshold rule and the seasonal window.
  - `model_params.yaml` holds the candidates' starting parameters (#107). It is checked on load: write decimals with a point (`0.001`, not `1e-3`, which YAML reads as text).
  - `tuned_params.yaml` (M6, #109) has the same format but names only what was tuned; each value replaces its starting one when the file exists. The number of trees is not a parameter, since the inner-fold search always picks it. A run prints which values were tuned, and `run.json` records them under `parameters` with the file's sha256. Check a new tuned file with `model_params.py` before committing it.
- **On Windows** with `core.autocrlf`, run DVC itself (`dvc status`, `dvc repro`) from a checkout with LF line endings or in the Airflow image: `dvc.lock` hashes the scripts and configs with LF endings, so a CRLF checkout shows every stage as changed. `train.py` and `evaluate.py` are not affected, and the data version they record ignores line endings.

### Model selection (#107)

```bash
python Model-Development/scripts/selection.py   # about 40 s; trains the baseline and the 3 candidates, then decides
```

- **What it does.**
  - Trains the baseline (`f1_baseline` in `gates.csv`, the seasonal model) and every model in `candidates` (`training.csv`), each a child of one MLflow selection run.
  - Ranks the candidates by validation F1, compared as exact fractions like the gates; a tie goes to the lower validation log loss.
  - The best one wins only if its F1 is at least the baseline's plus `f1_min_margin` (0.05, inclusive; ADR-026).
- **Exit codes.** 0 with a winner, 1 when no candidate beats the baseline by the margin, 2 on an error (an undefined baseline F1 is an error, ADR-026 `on_undefined = fail`).
- **By hand, write the reports elsewhere:** `python Model-Development/scripts/selection.py --reports-dir Model-Development/runs/selection` (about 30 s on a laptop). Without `--reports-dir` it rewrites `Model-Development/reports/`, the training stage's output, and `dvc status` then lists the stage's `reports` as modified.
- **Writes** `Model-Development/reports/` (`reports_dir`, gitignored; also logged to the selection run):
  - `selection.json`: the decision, the rule and every model's numbers, run folder and MLflow ids.
  - `comparison.csv` and `comparison.png`: validation F1 against the gate, with each model's training time, scoring time for one evening's rows and saved model size beside it.
  - `confusion_matrix.png`: the winner's validation counts at its threshold.
  - `test_slices.csv`, also in `selection.json`: the winner against the baseline on the test window, overall and on storm, freeze and heat days.
- **Test results by kind of day** (`slices.py`, rules in `Model-Development/config/slices.csv`).
  - The rules read the inputs known at the 18:00 cutoff, so a kind of day is what the model saw the evening before:
    - storm: an alert in effect and known by then, 1 inch of forecast snow or rain, or a 46 mph gust;
    - freeze: a forecast low at or below 32 F;
    - heat: a forecast high of 90 F or more.
  - The F1 gain over the baseline has a 95% bootstrap interval that resamples whole days (`bootstrap_resamples`, `bootstrap_seed`).
  - A kind of day with no surge has no recall, and with no surge and no alarm no F1 either. Those are reported as `null`, never 0.
  - On this data version the test window has 72 storm, 157 freeze and 9 heat days (3 heat-day surges), so the heat numbers carry little weight.
- **Each model's run folder** is `Model-Development/runs/<selection id>-<model>/`, as `train.py` writes it.

### Training stage (DVC, #107)

The selection is also a DVC stage, `select` in `Model-Development/dvc.yaml`. It has its own `Model-Development/dvc.lock`, so it never rewrites `Data-Pipeline/dvc.lock`, whose sha256 is the data version.

- **Its dependencies:**
  - `Data-Pipeline/config/feature_catalog.csv`;
  - the labels and features;
  - `Data-Pipeline/dvc.lock` (a new data version reruns it);
  - the `Model-Development/config` folder (a new `tuned_params.yaml` reruns it too);
  - every script `selection.py` loads (`tests/test_dvc_stage.py` checks the list).
- **Its output** is `Model-Development/reports/`.
- **Check it and get its reports** from an LF checkout, since the lock hashes the scripts with LF endings. From the repo root:

  ```bash
  dvc pull Data-Pipeline/data/processed/labels.parquet Data-Pipeline/data/processed/features.parquet   # the data version's labels and features, about 5 MB
  dvc pull Model-Development/reports          # the locked reports, about 140 KB; a bare `dvc pull` also fetches the pipeline's 2.3 GB
  cd Model-Development && dvc status select   # "Data and pipelines are up to date." when the lock matches the checkout
  ```

- **Lock a new result in the training image**, as CI runs it: "Run the training stage in the training image" under "Hyperparameter tuning (#109)" below. That is how the locks on main are made (#140, #139). Their `selection.json` records no commit, since the image has no git; the lock ties the reports to the code. Then commit `Model-Development/dvc.lock`.
- **The stage can also run under DVC,** from an LF checkout or the Airflow image:
  - `cd Model-Development && dvc repro --single-item select` (about a minute; `--single-item` leaves the data stages alone), then `python ../Data-Pipeline/scripts/dvc_push.py` to store the reports.
  - Its record names the commit. A `dvc.lock` that an earlier run rewrote counts as an uncommitted change, so run it once per clean checkout.
- **It fails and records nothing** when no candidate beats the baseline by the margin (`selection.py` exits 1).
- **XGBoost's numbers depend on the platform.**
  - The Linux `xgboost-cpu` build and the Windows build sum some floating-point values in a different order, so they grow a different XGBoost model. On data `a719afeb`, it has 89 trees in the images and 105 on a Windows laptop, each with its own threshold and confusion counts.
  - Validation F1 happens to land close (0.3317 against 0.3318), but test F1 does not (0.4391 against 0.4793).
  - Each platform repeats itself exactly. Logistic regression and LightGBM match across platforms, and the Airflow image and the training image gave the same numbers for every model.
  - Quote the locked reports' numbers.

### MLflow tracking (#107)

Every `train.py` run is also an MLflow run in the experiment `model-training` (`mlflow_experiment` in `training.csv`).

- **Where runs go** is M1's `tracking.setup` (#104).
  - When `MLFLOW_TRACKING_URI` names a server, runs go there, once it answers `/health`. From the host that is `http://127.0.0.1:5000` after `docker compose up -d --wait mlflow`.
  - If the server does not answer, the run stops within seconds, before training, with exit 2: `error: MLFLOW_TRACKING_URI is http://127.0.0.1:5000, but http://127.0.0.1:5000/health did not answer (...). Start the server with docker compose up -d --wait mlflow, or unset MLFLOW_TRACKING_URI to log to the local store`.
  - Otherwise they go to the local store `Model-Development/mlruns/` (gitignored): `mlflow.db` (SQLite) with the artifacts beside it.
  - `run.json` says which under `mlflow.where`. It never writes a server's address, which can hold a token.
  - What a run logs is `Model-Development/scripts/mlflow_runs.py`.
- **Where training runs:** on a laptop or in CI's training image (ADR-032), not on airflow-vm. No DAG trains a model there, no Airflow service mounts `Model-Development/`, and mlflow is not started there ("MLflow tracking server (#104)" above).
- **On Windows with output sent to a file or a pipe**, set `PYTHONUTF8=1` before logging to the server.
  - At the end of a server run, MLflow 3.17.2 writes a "View run ... at" line that starts with an emoji. Windows' default cp1252 encoding for files and pipes cannot encode it.
  - The run then exits 2 after all its work is written, and stays `RUNNING` on the server.
  - A Command Prompt or PowerShell window is not affected, and neither is the local store.
- **What a run logs.**
  - Tags: model, data version, git commit, split days.
  - Params: the threshold, what the model chose on the inner folds, every parameter used and the training settings.
  - Metrics: both splits, the inner-fold log loss, and the costs (training time, scoring time for one evening's rows, the saved model's size).
  - Files: the run folder's files and `inputs.json` (the feature list).
  - For a candidate, the model with its threshold.
  - A run that fails partway stays in MLflow as `FAILED`. A metric that cannot be computed is left out and named in the tag `undefined_metrics`.
- **Browse the runs.** Runs on the server show in its UI at http://127.0.0.1:5000. To browse the local store, run this from the repo root, with `mlflow` from `requirements.txt` (3.17.2, the server's version) installed:

  ```bash
  mlflow ui --backend-store-uri sqlite:///Model-Development/mlruns/mlflow.db   # http://localhost:5000
  ```

  When the compose server already holds port 5000, or on macOS, where AirPlay Receiver may hold it, add `--port 5001`.
- **Load a saved model.** Use `mlflow.sklearn.load_model("models:/<id>")` (the id is in `run.json` under `mlflow.model_uri`), or `joblib.load("Model-Development/runs/<run id>/model.joblib")`. `predict` gives the surge flag at the run's threshold and `predict_proba` the probability. Both need scikit-learn and the model's own library, not this repo's code. Load models only from this project's own store: cloudpickle and joblib can run code while loading.

### Hyperparameter tuning (#109)

`tune.py` searches each candidate's settings with Optuna on the train years, and `compare_tuned.py` compares what it found with the starting values on validation 2024. Neither changes what the training stage trains: `tuned_params.yaml` changes only through the reviewed promotion below. From the repo root:

```bash
python Model-Development/scripts/tune.py                                # about 45 minutes for the three studies (macOS arm64, 10 cores)
python Model-Development/scripts/compare_tuned.py                       # about 30 seconds; the starting values against best_params.yaml on 2024
```

- **Every run rewrites the committed files in `Model-Development/tuning/`**, a short one included: `--models` and `--trials` leave only that run's models in `summary.json`, `importance.csv` and `best_params.yaml`, and `compare_tuned.py` writes a new `comparison.json`. For a smoke check or a timing run, give both scripts a copy of `tuning.csv` whose `study_dir` is in the gitignored `Model-Development/runs/` ([Model-Development README](../Model-Development/README.md#hyperparameter-tuning-with-optuna-m6), "How to run it").
- **A study** takes its settings from `Model-Development/config/tuning.csv` and its search space from `tune.SPACES`.
  - Trial 0 is the starting values of `model_params.yaml`, so every study compares tuning with them.
  - A trial fits on the train years only, once per seed in `trial_seeds`; logistic regression has no seed and is fitted once. Its value is the mean fold F1: each inner fold year (2019, 2022, 2023) is scored at the threshold the shared rule picks on that year. Validation 2024 and test are never read.
- **The confirmation** refits trial 0 and the `confirm_top` best other trials on `confirm_seeds`, seeds no trial used.
  - A setting whose mean inner-fold log loss is more than `guard_ratio` times trial 0's is not eligible.
  - The eligible setting with the highest mean fold F1 is the candidate. It is an improvement only when its mean gain over trial 0, paired by seed, is more than `stable_se` standard errors. Otherwise the starting values are kept.
  - Logistic regression pairs the three fold years instead and fits nothing new: a weaker check, which keeps the study's luck in ranking its trials.
- **Writes** `Model-Development/tuning/` (committed):
  - `<model>.json`: every trial's settings and scores, and the confirmation. `tune.load_study` rebuilds the study for M10 (#113).
  - `importance.csv`: each setting's importance for the log loss and for the fold F1 (fANOVA, seeded).
  - `summary.json`: what each confirmation decided.
  - `best_params.yaml`: the improvements, in the `tuned_params.yaml` format. No training run reads it.
  - `comparison.json`, from `compare_tuned.py`: every model's 2024 numbers in both runs and, for a tuned model, the share of rows with the same call and a paired bootstrap over whole days of the F1 and log loss gains. Its run folders go to `Model-Development/runs/`, never `reports/`.
- **MLflow** (`model-tuning`): a `tune-<model>` run per study, with a child run per trial and per confirmed setting and the decision as a tag; a `tune-summary` run with the files; and a run per comparison with both selections nested.
- **Promote tuned values** only after the comparison is reviewed in a PR:
  1. `python Model-Development/scripts/tune.py --activate` runs the studies again and writes `best_params.yaml`'s values into `tuned_params.yaml` (the same seed, platform and data version give the same studies).
  2. `python Model-Development/scripts/model_params.py` checks the file and marks the tuned values.
  3. Run the training stage in the training image (next bullet). Commit `tuned_params.yaml` with `Model-Development/dvc.lock`.
- **Run the training stage in the training image**, as CI does, so the locked reports are CI's numbers. The image has no DVC and no git (ADR-032): it runs the stage's command, and DVC on the host records the result. From the repo root, after the data pull:

  ```bash
  docker build -f Model-Development/Dockerfile -t brt-train:local .
  A=$(mktemp -d); ARTIFACTS_DIR=$A IMAGE=brt-train:local bash .github/scripts/in_image.sh python Model-Development/scripts/selection.py
  rsync -a --delete "$A/reports/" Model-Development/reports/
  cd Model-Development && dvc commit -f select && dvc status select   # writes dvc.lock; then "Data and pipelines are up to date."
  python ../Data-Pipeline/scripts/dvc_push.py                         # store the reports
  ```

  `-f` skips DVC's question about the changed inputs. The image's `selection.json` records no commit, as in CI; the lock ties the reports to the code.
- **Current state** (data `a719afeb`, 2026-11-12): `tuned_params.yaml` sets nothing, so every candidate trains with its starting values. Only LightGBM's confirmation found an improvement on the train years, and on 2024 it tied the starting values: F1 0.343675 against 0.343529, with the gain's 95% interval [-0.0161, +0.0148] (`comparison.json`). The studies belong to that data version: run both scripts again on a new one.
- **Platforms.** The committed studies come from macOS (arm64). XGBoost's fits differ slightly between platforms ("Training stage" above), so its study repeats exactly only on the same platform. LightGBM and logistic regression match across platforms in the selection; their studies were not rerun in the Airflow image. The locked reports come from the training image: XGBoost's 2024 F1 is 0.331683 there and 0.336735 on macOS, and LightGBM's is 0.343529 on both. `compare_tuned.py` runs on the host, where git can record the commit, so the XGBoost rows of `comparison.json` are the macOS value.
- **The model bias check** follows in its own section: "Model bias check (#110, ADR-033)".

### Model bias check (#110, ADR-033)

The bias check of the model: ADR-026's fairness gate on validation, the groups #32 found reported on validation and test, and selection after bias. It runs in the model workflow's `step_evaluate` and, for one run, from `bias.py`. Every command here was run on main at `2afe4bc` on 2026-11-14 (macOS arm64, Docker Desktop), on data `a719afeb`.

**In the workflow.** `step_evaluate.py` runs the check on every candidate. Nothing extra is needed: the model workflow runs it, and so does the local real chain. To run the chain up to the evaluate step, as a pull request does, from the repo root:

```bash
dvc pull Data-Pipeline/data/processed/labels.parquet Data-Pipeline/data/processed/features.parquet
docker build -f Model-Development/Dockerfile -t brt-train:local .
A=$(mktemp -d); export IMAGE=brt-train:local ARTIFACTS_DIR=$A
for s in pull_data train evaluate; do bash .github/scripts/in_image.sh python Model-Development/scripts/steps/step_$s.py --artifacts artifacts || break; done
bash .github/scripts/in_image.sh python Model-Development/scripts/gates.py --metrics artifacts/metrics.json --out artifacts/gate_report.json
```

`step_evaluate` prints:

```
winner lightgbm: best validation F1 and its fairness gate passes; validation F1 0.3435; baseline seasonal 0.1219
bias lightgbm: gap 0.043 (pass)
bias xgboost: gap 0.046 (pass)
bias logreg: gap 0.015 (pass)
group lower: 80 of 197 surge days caught
group higher: 66 of 182 surge days caught
excluded Harbor Islands: 0 of 0 (ungrouped)
ADR-026 neighborhood condition holds for Fenway, West End; two-part condition does not hold
```

- **Selection after bias.** The candidates are ranked by validation F1, then log loss, then name, and the winner is the first whose fairness gate passes. If none passes, the best F1 is kept so that `gates.py` blocks it and says why. `selection.py`'s margin is not applied here; `gates.py` alone decides promotion.
- **Writes** to `$A` (the workflow's `model-artifacts` upload):
  - `metrics.json`: the gates' input, with the winner's per-group counts.
  - `evaluation.json`: the winner (`winner`, `winner_run`), the ranking with each candidate's fairness gate (`ranking`), why the winner was picked (`selected`), the rule (`rule`), the reopen conditions (`reopen_conditions`) and the path of the winner's report (`bias_report`).
  - `bias/`: the winner's report on validation only (the four files below). No test number enters the step.
- **MLflow.** The four files go to the winner's run under `bias/`, with the tags `bias_gate` (`pass` or `fail`), `bias_reopen_neighborhoods` (`Fenway;West End`, or `none`) and `bias_reopen_two_parts`, and the metric `validation_worst_group_recall_gap` (0.043454).
- **Exit 2** (pipeline failed) when the check cannot run: a missing or bad `slice_groups.csv`, counts that disagree with `validation_counts.json`, or an MLflow error.

**One run, validation and test.** `bias.py` writes the same report for both splits, for the selected run or any `train.py` run:

```bash
bash .github/scripts/in_image.sh python Model-Development/scripts/bias.py --run Model-Development/runs/ci-lightgbm   # about 7 s; same $A and IMAGE as above
bash .github/scripts/in_image.sh python Model-Development/scripts/bias.py --run Model-Development/runs/ci-lightgbm --out-dir artifacts/bias-cli --no-mlflow
```

The first prints `lightgbm: fairness gate pass, gap 0.043 (lower against higher), limit 0.15; ADR-026 neighborhood condition holds for Fenway, West End; two-part condition does not hold; wrote Model-Development/runs/ci-lightgbm`. The second prints the same line ending `wrote artifacts/bias-cli`.

- **Writes** `bias.json`, `bias_slices.csv`, `bias_report.md` and `bias_recall.png` to the run folder, or to `--out-dir`.
- **Logs** them to the run's MLflow run under `bias/`, with the same tags and metric, unless `--no-mlflow`. On a run `step_evaluate` already logged, the files replace the validation-only ones.
- **Exits** 0 when the gate passes, 1 when it fails, 2 when it cannot evaluate (a bad run folder or config, or an MLflow error), as `gates.py` does.
- **On the host** it runs too, for example `python Model-Development/scripts/bias.py --run "$A/runs/ci-lightgbm" --out-dir <dir> --no-mlflow`, with the same result. It reads `predictions.parquet` and never loads the model, so LightGBM's `libomp` isn't needed on macOS. A `train.py` run on the host works the same way: `--run Model-Development/runs/<run id>`.

**Reading the report** (`bias_report.md`):
- **Gated:** the two ACS poverty groups of `poverty_groups.csv`. The gap, the floor of 5 surges with pooling and the 0.15 limit come from `gates.csv` through `gates.evaluate()`, so the report and `gates.py` cannot disagree.
- **Reported, not gated:** people of color, limited English, flood zone and each neighborhood, from Fairlearn's `MetricFrame`. A group under the floor is merged with its family's other small groups.
- **Diagnostic:** the higher-poverty group in two parts, its student areas and the rest (#126).
- **ADR-026 reopen conditions:** a neighborhood with at least 5 validation surges whose recall is more than 0.15 below its own poverty group's, and the two parts differing by more than 0.15. They're checked only while the gate passes. A condition holding doesn't block promotion: tell ADR-026's owner (Prit) on the PR. West End and Fenway hold on this data version, and ADR-026's note of 2026-11-12 says not to reopen for them.
- **Residual reporting bias:** storm requests per 1,000 residents a year by poverty group, from `features.parquet` (0.63 higher against lower on validation). It says how much less the higher-poverty group reports, which the labels still carry.

**When the gate fails.** `gates.py` exits 1. On main that fails the workflow; on a pull request it only warns. ADR-033 ("Revisit when") then asks for #110's mitigation (reweighting, per-group thresholds or resampling), with before and after numbers, in a reviewed PR.

**Regenerate `slice_groups.csv`** (host only). The training image has neither geopandas nor the static layers, so the reported groups are frozen in `Model-Development/config/slice_groups.csv`. Rewrite it after a change to the ACS groups, the student-area rule (`student_area_factor` in `Data-Pipeline/config/bias_slicing.csv`) or the static layers. It needs the static layers in `Data-Pipeline/data/interim/static/` ("Static layers" above, or `dvc pull Data-Pipeline/data/interim/static`, the output of the `ingest_static_layers` stage, instead of a bare `dvc pull` of all the data, about 2.26 GB):

```bash
python Data-Pipeline/scripts/model_groups.py                                                    # about 6 s: "wrote 24 neighborhoods to Model-Development/config/slice_groups.csv"
python -m pytest Data-Pipeline/tests/test_bias_slicing.py -k "model_groups or model_bias" -v    # 3 passed
```

- **The drift test** is `test_the_model_bias_groups_file_matches_this_code`. It rebuilds the file from #32's code and the static layers, and fails if the committed copy differs. It skips without the static layers, so it skips in CI and in the compose test service: run it on a host that has them before committing a change to the groups.
- **It's not a DVC stage,** so neither `Data-Pipeline/dvc.lock` nor the data version changes. `Model-Development/config` is a dep of the `select` stage, though: after changing `slice_groups.csv`, refresh that stage in the training image ("Hyperparameter tuning (#109)", "Run the training stage in the training image") until `dvc status select` is clean, and commit the file with `Model-Development/dvc.lock`, as #109 does for `tuned_params.yaml`.
- **Poverty** isn't in this file. The gate's groups are `poverty_groups.csv`, checked by sha256 in `gates.csv`, and change only by ADR-026.

### Sensitivity analysis (#113)

`sensitivity.py` explains the selected model: SHAP values on the test window, and the tuning settings' fANOVA importance in M6's studies. It changes no model or setting, and neither the training stage nor CI runs it. What each file holds is in the Model-Development README's [Sensitivity analysis (M10)](../Model-Development/README.md#sensitivity-analysis-shap-and-hyperparameter-importance-m10). From the repo root:

```bash
python Model-Development/scripts/selection.py --reports-dir Model-Development/runs/selection   # about 40 s; skip it when this machine already has the selection's run folders
python Model-Development/scripts/sensitivity.py --selection Model-Development/runs/selection/selection.json --out Model-Development/runs/sensitivity   # about 10 s
```

- **Run it where the selection ran.** It loads `model.joblib` from the run folder that `selection.json` names, and run folders exist only on the machine that ran `selection.py`: neither git nor DVC stores them.
  - The locked `reports/selection.json` (`dvc pull`) comes from the training image, so on a laptop the run stops with "has no model.joblib; run selection.py again".
  - `--selection FILE` explains another selection whose run folders are on this machine.
- **The venv needs `shap`.** `shap==0.54.1` came with #113, so in a venv set up before it, run `pip install -r Data-Pipeline/requirements.txt` again. Without it, the run stops at `import shap` with a traceback (exit 1). Its MLflow run has already started by then, and stays `FAILED`.
- **Keep both steps' files out of `reports/`.** `Model-Development/reports/` is the training stage's DVC output, and DVC does not ignore anything in it. Without `--reports-dir`, `selection.py` rewrites the stage's own five files there; without `--out`, `sensitivity.py` writes `Model-Development/reports/sensitivity/` into it. While such files are there, `dvc status` lists the `select` stage's `reports` as modified, and `dvc commit -f select` would record them as the stage's output. `--reports-dir Model-Development/runs/selection` and `--out Model-Development/runs/sensitivity` keep them in a gitignored folder that no stage owns.
- **In the training image**, which needs no packages on the host, the selection and the analysis share one artifacts folder. After `docker build -f Model-Development/Dockerfile -t brt-train:local .`:

  ```bash
  A=$(mktemp -d); export ARTIFACTS_DIR=$A IMAGE=brt-train:local
  bash .github/scripts/in_image.sh python Model-Development/scripts/selection.py     # about a minute
  bash .github/scripts/in_image.sh python Model-Development/scripts/sensitivity.py   # about 6 s; writes $A/reports/sensitivity/ and $A/mlruns/
  ```

  The default reports folder and output are then inside `$A`, outside the checkout.
- **It stops, exit 2, printing `sensitivity:` and the problem.** Four of the stops also say to run `selection.py` again:
  - `selection.json` comes from another data version;
  - a run folder has no `model.joblib`;
  - the test rows differ from the run's `predictions.parquet`;
  - a model no longer gives back its run's test probabilities (to within 1e-9).

  It also stops when a tree model's SHAP values miss its probability by more than 1e-6, when the test split has no scored rows, and when `selection.json`, `training.csv` or `tuning.csv` is missing or invalid.
- **MLflow:** one run, `sensitivity-<model>`, in the experiment `model-sensitivity`. It goes to the server in `MLFLOW_TRACKING_URI`, else to the `mlflow_store` named in `training.csv`.
- **It repeats.**
  - A rerun on #113's image selection (2026-11-13) gave the same files byte for byte, except `shap_beeswarm.png`, whose dots shap draws in a random order.
  - New selections on main (2026-11-14), on macOS and in the image, gave identical SHAP numbers: `shap_importance.csv` and `shap_examples.csv` byte for byte, and the same SHAP and check blocks in `sensitivity.json`.
  - The tuning importances depend on the platform. They match `importance.csv` on the machine that ran the studies; on Linux they differ by up to 0.004 (0.0037 measured), in the same order. `hp_importance.csv`, the LightGBM and XGBoost importance charts and the tuning lines of `report.md` differ with them.
  - The other charts, except the beeswarm, are not byte-identical between the platforms either, but they match pixel for pixel: only their PNG compression differs.

### Model registry (#111, ADR-006)

The Vertex AI Model Registry in project 2 holds one model, `surge-forecast`; every push is a new version of it. The settings are in `Model-Development/registry/registry.csv`, not in `Model-Development/config`, because the training stage depends on that whole folder and a registry setting must not retrain the model. Credentials are Application Default Credentials: the CI identity in GitHub Actions (#131), or `gcloud auth application-default login` on a laptop. Calls are billed to project 2, so a personal login needs no quota project.

- **Credentials in the training image** (ADR-035). On main, only the re-score, registry push and set champion steps get ci-writer's credentials file, mounted read-only by `in_image.sh` with `MOUNT_GCP_CREDENTIALS=1`; every other step and every pull request run has none. To run one of these steps in the image from a laptop, after `gcloud auth application-default login`:

  ```bash
  MOUNT_GCP_CREDENTIALS=1 GOOGLE_APPLICATION_CREDENTIALS=~/.config/gcloud/application_default_credentials.json \
    ARTIFACTS_DIR=<dir> IMAGE=brt-train:local bash .github/scripts/in_image.sh python Model-Development/scripts/steps/step_rescore_champion.py --artifacts artifacts
  ```

  A user login is billed through the quota project `vertex_client.py` sets for user credentials only (project 2). Every other credential type gets none (the CI identity's Workload Identity, service accounts, impersonated service accounts, compute credentials): with one, the token exchange is billed to project 2 by the GitHub identity and fails with `403 USER_PROJECT_DENIED` on iamcredentials. The file is your own login: never set the flag on a step that does not need project 2.
- **Aliases.** `candidate` is the newest pushed version, `production` the champion, `previous` what a rollback restores. `default` is never used: Vertex moves it by itself when a version is deleted.
- **One run, in this order** (`registry.py` subcommands; on main the model workflow, #112, calls them through `step_rescore_champion.py`, `step_registry_push.py` with `--evaluation artifacts/evaluation.json`, and `step_set_champion.py`):
  1. `rescore --metrics <gates input>`: downloads the `production` version from the model bucket, checks its `model.joblib` against the sha256 in its `metadata.json`, scores it on the validation rows of this data version with the shared threshold rule, and writes the `champion` block into the gates input (null with no champion). Exits 2 when the champion needs an input this data does not have, or does not load.
  2. `gates.py --metrics <gates input> --out gate_report.json` (ADR-026).
  3. `push --gate-report gate_report.json [--image-digest sha256:...] --out push.json`: only for `promote` or `keep_champion`. Uploads the winner's files to `gs://boston-resilience-twin-p2-models/surge-forecast/<run id>/<MLflow run id>/` (never overwritten; the MLflow run id makes the folder new for every training run, since the workflow's run ids are always `ci-<model>`), with `metadata.json`: metrics, data version, git commit, MLflow run id, image digest, the train, validation and test windows, the `gates.csv` sha256 and every file's sha256. Registers the version, gives it `candidate`, and tags the MLflow run with `registry_version` when MLflow answers. It refuses a run trained on a tree with uncommitted changes; `--dry-run` only warns and prints the plan.
  4. `promote --push-record push.json --gate-report gate_report.json --out promotion.json`: the rollback rule. With `promote`, the old champion gets `previous` and the pushed version `production`; with `keep_champion`, nothing moves. It refuses a gate report whose champion is not the version holding `production` on this data version, and a gate report other than the one the push uploaded (the version's `gate_report` label).
- **Without project 2 access** `rescore` leaves `champion` null, `push` logs `registry push skipped: ...` and writes `{"skipped": ...}` to `--out`, and `promote` skips on that record. All exit 0, so the run still succeeds, with one exception: in the image without `GITHUB_SHA`, run.json records no commit, so `push` stops (exit 2) before it checks access; the local chain in CLAUDE.md sets `GITHUB_SHA` for that reason. On main the steps pass `--require-access`: ci-writer's credentials are always mounted there (ADR-035), so no access fails the step (exit 2) and Slack names it, instead of a green run that registered nothing. The push step on main also fails without `GITHUB_SHA` or without the registry digest of the training image. Only a refusal of the first call is a skip: once project 2 has answered, a 401 or 403 (a missing role, expired credentials) is an error and exits 2, so a run cannot go green with the registry half changed.
- **Upload refused with 400 "Vertex AI Service Agent ... does not have permission to access Artifact Registry repository"**: `models:upload` checks that project 2's Vertex AI service agent can read the version's image. `Deployment/terraform-project2/iam.tf` grants it `artifactregistry.reader` on `brt-images` (ADR-030, note of 2026-11-15); if the grant is missing, a project 2 admin runs `terraform plan` and `apply` there, then reruns the failed job (`gh run rerun <run id> --failed`), which trains again and so writes a new model folder (next item). The first real push (version 1, 2026-11-15) was also the first time `ci-writer` polled the upload operation and moved aliases, so a new 403 there is checked against the `modelRegistrar` custom role in the same file first.
- **A push that failed after uploading** (the files are in `gs://boston-resilience-twin-p2-models/surge-forecast/<run id>/<MLflow run id>/` but no version names them) cannot be pushed again from the same training run: the bucket never overwrites, so the second try fails on the first file. Rerun the model workflow, which trains again under a new MLflow run id and so writes a new folder. The orphaned folder costs cents; after `registry.py status` shows no version naming it, a bucket admin may delete it (`gcloud storage rm -r gs://boston-resilience-twin-p2-models/surge-forecast/<run id>/<MLflow run id>/`; `ci-writer` cannot delete).
- **A promotion that failed partway.** If moving `production` fails, `promote` puts `previous` back and exits 2. If putting it back fails too, it exits 2 with both errors and the alias state, for example "`previous` is on version 4 and should be on version 3; `production` is still on version 4". Run `registry.py status`, then move `previous` back to the named version (or remove it) with the Vertex AI `mergeVersionAliases` call, or in the console's version list. `production` has not moved, so the champion is unchanged.
- **See what serves:**

  ```bash
  python Model-Development/scripts/registry.py status
  ```

- **Roll back** (a person runs it; no access is an error here):

  ```bash
  python Model-Development/scripts/registry.py status                      # check which version holds what first
  python Model-Development/scripts/registry.py rollback                    # production back to the version holding previous
  python Model-Development/scripts/registry.py rollback --to <version>     # or to a named version from status
  ```

  After a plain `rollback`, `production` and `previous` name the same version until the next promotion (ADR-006 step 5). `rollback --to <version>` moves only `production`: `previous` stays where it was, or stays unset. Exercised live on 2026-11-16: `rollback --to 2` then `rollback --to 1`, each exit 0, with `production` back on version 1 (README, "Model registry", M8). Only the aliases move: there is no forecast API on Cloud Run yet, so no traffic moves.
- **The champion loads with today's libraries.** A scikit-learn or XGBoost upgrade that cannot read an old `model.joblib` makes `rescore` exit 2, naming the error. Load models only from the project's own bucket: joblib can run code while loading.

### dvc.lock check (#111)

CI fails when a code dependency in `Data-Pipeline/dvc.lock` or `Model-Development/dvc.lock` (a script, a config file or folder, another lock) no longer matches the file in the tree, because the data version a model records is the sha256 of a lock. Data dependencies are not checked: they are not in git. A folder is hashed from its git-tracked files only, as a CI checkout has it, so a local `__pycache__` or scratch file is no mismatch, while a new file counts once it is added to git. Run it locally from an LF checkout:

```bash
python Model-Development/scripts/lock_check.py
```

It names each stale dependency and prints the `dvc repro --single-item <stage>` command that refreshes the lock; refresh it as in "Training stage (DVC, #107)" or "Stages (#18, ADR-024)" and commit the lock.

### Training image package lock (#111)

`Model-Development/requirements.lock` holds every package of the training image, transitive ones included, and the Dockerfile installs `requirements.txt` with `-c requirements.lock` (ADR-032, note of 2026-11-15). It was taken by `pip freeze` inside the image that registry version 1 records, so every later image holds the libraries the champion was trained with. Without it, a new release of a dependency (scipy, threadpoolctl, anything MLflow pulls in) would reach the next build unseen. `test_steps_requirements.py` fails when a pin in `requirements.txt` differs from the lock or a direct package is missing from it, before any build, and when the lock header's `# packages:` count or `# base:` image disagrees with the file or the Dockerfile's `FROM`. The model workflow's "Check the image against the lock" step, right after the build on every ref, diffs the built image's `pip freeze` against the lock and fails on any difference: a package in the image that the lock lacks, a lock line the image lacks, or a version pip installed differently. It cannot catch a version edited by hand that pip can install, because `-c` installs the edited version and the freeze then matches the lock; a hand edit is caught in review, where the lock's diff shows in the PR. The Dockerfile's base is pinned by digest (`python:3.12.13-slim@sha256:229a2c5b...`, the base version 1's image was built on: its uncompressed layers are the same), so a rebuilt tag cannot move the image either.

- **Check an image against the lock** (from the repo root; the lock's lines are what `pip freeze` prints, after its comment header):

  ```bash
  docker build -f Model-Development/Dockerfile -t brt-train:local .
  docker run --rm --entrypoint pip brt-train:local freeze | diff <(grep -v '^#' Model-Development/requirements.lock) - && echo "image matches the lock"
  ```

  On 2026-11-15 a linux/arm64 build and a linux/amd64 build (CI's platform) both printed `image matches the lock`.
- **Read the packages of a registered version's image**, for example to compare with the lock (after `gcloud auth configure-docker us-east1-docker.pkg.dev`, once per machine; the digest is `training_image_digest` in the version's `metadata.json`):

  ```bash
  docker run --rm --platform linux/amd64 --entrypoint pip us-east1-docker.pkg.dev/boston-resilience-twin-p2/brt-images/brt-train@sha256:<digest> freeze
  ```

- **Change a package** (bump a pin in `requirements.txt` or add one). The lock must change in the same PR, or the build fails on the conflict. Keep everything else where it is: rebuild the lock with the old lock as constraints, minus the packages that change. The commands write the whole file, header included: the fixed comment lines are kept, and the `# source:`, `# base:` and `# packages:` lines are written from `SOURCE`, the Dockerfile's `FROM` line and the frozen list, so the lock is made on exactly the base the image builds on:

  ```bash
  P='numpy'   # the packages whose pins change, separated by |
  L=Model-Development/requirements.lock
  SOURCE="requirements.txt bumps numpy (PR #<n>), every other package kept from the previous lock"
  BASE=$(sed -n 's/^FROM //p' Model-Development/Dockerfile)
  T=$(mktemp -d); grep '^#' "$L" | grep -Ev '^# (source|base|packages): ' > "$T/fixed.txt"
  grep -v '^#' "$L" > "$T/all.txt"
  if [ -n "$P" ]; then grep -Eiv "^($P)==" "$T/all.txt"; else cat "$T/all.txt"; fi > "$T/rest.txt"
  docker run --rm --platform linux/amd64 -v "$PWD/Model-Development:/m:ro" -v "$T/rest.txt:/c.txt:ro" "$BASE" \
    sh -c 'pip install -q --root-user-action=ignore --disable-pip-version-check -r /m/requirements.txt -c /c.txt && pip check >&2 && pip freeze' > "$T/freeze.txt"
  { cat "$T/fixed.txt"
    printf '# source: %s\n# base: %s, linux/amd64\n# packages: %s\n' "$SOURCE" "$BASE" "$(grep -c . "$T/freeze.txt")"
    cat "$T/freeze.txt"; } > "$L"
  ```

  If pip reports a conflict with a pinned dependency, add that package to `P` too and run it again. Then run `test_steps_requirements.py` and the image check above. With nothing in `P` (`P=''`) and `SOURCE="$(sed -n 's/^# source: //p' "$L")"` (the current `# source:` text, read from the lock rather than pasted: it holds an apostrophe), the commands give back the lock unchanged. To move the base image, change the digest in the Dockerfile's `FROM` first, in the same PR. After the merge, the main run re-scores the champion with the new image; if it cannot load the old `model.joblib`, the re-score step exits 2 and Slack names it ("Model registry (#111, ADR-006)", "The champion loads with today's libraries").
- **Never edit a version by hand**, and never regenerate the whole lock from scratch without a reason in the PR: every transitive package would move at once.

## Model CI/CD pipeline (#123)

`.github/workflows/model.yml` (ADR-028, ADR-032) trains the baseline and the candidates in the training image, picks the winner after the bias check, applies the promotion gates and checks that the saved model reloads. What it is and how to run its steps on a laptop is in `Model-Development/README.md`, "Model CI/CD pipeline and training image". On main it also re-scores the champion, registers the winner in Vertex AI Model Registry and keeps or changes the champion (#111, ADR-006, ADR-035); the registry itself is in "Model registry (#111, ADR-006)" above. Commands below were run on 2026-11-15 (the CI ones against the files and logs GitHub still holds); those that read CI use main's run 43781040573 (commit `d700173`, 5 minutes 26 seconds, gates: `keep_champion`, version 4 registered as `candidate`) and, where the text is about it, the dispatch run 43560763834.

### Start a run

- **A pull request** starts it with no action: the workflow runs on every pull request. A newer push to the same branch cancels the older run.
- **A push to main** (a merge) runs it as `ci-writer` and pushes the image. The champion re-score runs before the gates; with passing gates, the registry push and the champion step run after the reload check and write to project 2 (a new version of `surge-forecast`, and the `production` alias on `promote`).
- **A manual dispatch** is enabled (`workflow_dispatch`) and always runs the pipeline, whatever changed. On main it is a main run: it pushes an image to Artifact Registry, registers a model version in project 2 and posts to Slack, so use it deliberately. Run 43560763834 (a dispatch on main, success) pushed an image and posted to Slack; it ran before the registry steps were real.

```bash
gh workflow run model.yml --ref main
```

```bash
gh run list --workflow model.yml --branch main --limit 5       # newest first: status, title, run id, time
gh run list --workflow model.yml --event pull_request --limit 3
```

A pull request run takes about 3 minutes (2 m 53 s on run 43782266734) and a main run about 5 (5 m 26 s on run 43781040573); a run is stopped after 30 minutes. The pipeline starts only when a changed file is under `Model-Development/`, or is `model.yml`, `.github/scripts/in_image.sh`, `Data-Pipeline/dvc.lock` or `Data-Pipeline/config/feature_catalog.csv`. A pull request that only edits `Model-Development/README.md` still runs it.

### The `model-ci` required check

`pipeline` is skipped when no model file changed, and GitHub counts a skipped required job as passed, which would also hide a failed `changes` job. So the required check is `model-ci`, a third job with `if: always()`: it passes when `pipeline` succeeded, or when `changes` found no model file and `pipeline` was skipped, and fails on anything else, including a failed `changes`. Never mark `pipeline` as required, and if the job `model-ci` is renamed, change the branch rule too, or every pull request waits for a check that never reports.

```bash
gh api repos/PritKalariya/boston-resilience-twin/branches/main/protection/required_status_checks --jq '.contexts[]'
gh run view 43518003043 --json jobs --jq '.jobs[]|.name+": "+.conclusion'
```

The first prints `Lint and test (Python 3.12)` and `model-ci` (the rule is also "up to date before merging"). The second is a pull request that touched no model file: `Detect model changes: success`, `model-ci: success`, `Train, evaluate, gate: skipped`, and `model-ci`'s log says `changes=success model_changed=false pipeline=skipped`. A pull request with a model change shows all three jobs run (run 43544972672). A fork pull request gets no Google token, so its `pipeline` fails at the auth step: a maintainer reruns it from a branch of this repository.

### Read a run

```bash
gh run view <run id>                                    # the jobs and their results; <run id> is the id the list above prints
gh api repos/PritKalariya/boston-resilience-twin/actions/jobs/$(gh run view <run id> --json jobs --jq '.jobs[]|select(.name=="Train, evaluate, gate")|.databaseId')/logs | sed 's/\x1b\[[0-9;]*m//g' | grep -E 'pushed |"decision"|Slack message'
D=$(mktemp -d); gh run download <run id> -D "$D"        # the artifacts, kept 90 days
jq '.decision, .f1_gate.reason, .fairness_gate.reason' "$D/model-artifacts/gate_report.json"
jq -r '.winner, .selected' "$D/model-artifacts/evaluation.json"
```

On run 43781040573 the first command prints the three jobs, each with a check mark: `Detect model changes` in 10s, `Train, evaluate, gate` in 5m6s and `model-ci` in 3s. The second prints (each line behind a timestamp) the `pushed ...brt-train@sha256:b2eb79f2...` line, three `"decision": "keep_champion"` lines (the gate report, the push record's `metadata.gate` and the promotion record) and `Slack message sent: training complete`. The last two print `"keep_champion"`, `margin 0.221623 >= threshold 0.05`, `gap 0.043454 <= threshold 0.15`, then `lightgbm` and `lightgbm: best validation F1 and its fairness gate passes`. The decision is `keep_champion` and not `promote` because the champion was re-scored on this data version and the candidate's validation F1 (0.343529) equals its. (`gh run view <run id> --log` printed nothing with gh 2.46.0, so the log comes from the API.) The Notify Slack step names the first failed step, and the artifacts are uploaded even when a step failed, so the folder holds what ran before it. `bias/bias_report.md` is the winner's validation bias report and `evaluation.json` lists ADR-026's reopen conditions. The files of the registry steps (`champion_rescore.json`, `push.json`, `registry.json`, `promotion.json`, and `champion.json` after a `promote`) are listed in the README's "What it produces".

### Gate failed (exit 1)

`gates.py` exits 1 when a candidate does not beat the seasonal baseline by 0.05 F1, or the worst-group recall gap is above 0.15; `gate_report.json` has decision `blocked` and says which gate in `f1_gate.reason` and `fairness_gate.reason` (print them with the `jq` line above). Slack says "gate failed" and "Model not pushed".

- **On a pull request** the run stays green and `model-ci` passes: the log and the job summary show a warning, "Gates failed (not a merge blocker)". Merging code does not promote a model. Read the numbers and decide whether the code change caused it (compare with main's newest `gate_report.json`).
- **On main** the run fails and nothing after the gates runs, so no reload check, registry push or champion step. The image was already pushed right after the build (every main run pushes one), so a failed run still has an image, and the champion re-score has run (it only reads the registry).
- **The fix is never in `gates.csv`.** ADR-026 froze its thresholds and the poverty groups before any model trained, and the build fails if `poverty_groups.csv` no longer matches its sha256. Improve the model or the data in a new pull request; a change to a threshold is a new ADR by its owner.

### Pipeline failed (exit 2)

Slack says "pipeline failed" and names the step. Look at that step's log first. Every run stops at its first failed step.

- **Authenticate to Google Cloud** (`ci-reader` on pull requests and branches, `ci-writer` on main only): a fork pull request has no token and fails here by design. Otherwise the Workload Identity provider or the identity's grant in project 2 (#131, ADR-030) changed; do not work around it in the workflow.
- **Pull the training data (DVC)**: an error such as `Anonymous caller does not have storage.objects.get access ... 401` means the identity cannot read the bucket in project 1; `::error::<file> is missing or empty` means the pull wrote nothing. On a laptop, `dvc status -c Data-Pipeline/data/processed/labels.parquet Data-Pipeline/data/processed/features.parquet` prints `Cache and remote 'gcs' are in sync.` when the commit's data is on the remote; if not, the data was never pushed (`dvc_push.py`, "Versioned data (DVC)" below).
- **Build the training image**: the Dockerfile installs `requirements.txt` with `-c requirements.lock` (#155), so a pin in `requirements.txt` that conflicts with the lock fails `pip install`; `pip check` found an inconsistent package set; or `gates.py --validate-config` failed because `gates.csv` or `poverty_groups.csv` changed without its sha256. Reproduce on a laptop:

  ```bash
  docker build -f Model-Development/Dockerfile -t brt-train:local .
  docker run --rm brt-train:local python Model-Development/scripts/gates.py --validate-config
  ```

  The second prints `18 gate settings loaded` and both sha256 values, and exits 0.
- **Check the image against the lock** (the step right after the build): the built image's `pip freeze` differs from `Model-Development/requirements.lock`, so the step prints the `diff` (`<` is the lock, `>` the image) and `::error::the image's pip freeze differs from Model-Development/requirements.lock`, and fails. A package in the image that the lock lacks, a lock line the image lacks, and a version pip installed differently all fail it; on a passing run it prints `image matches the lock: 95 packages` (run 43781040573). Reproduce and fix it with "Training image package lock (#111)": [check an image against the lock](#training-image-package-lock-111), and change a package only there, in the same PR as the `requirements.txt` change.
- **A step** (`Check the data`, `Train`, `Evaluate`, `Reload check`) printed `error: ...` and exited 2. Run the chain from the README on the same data version: `pull_data` stops on a file that is missing or not parquet, `train` on a model that failed or an input whose missing share moved ("Training interface (#106)" above), `evaluate` on a run trained on another data version, `reload_check` when the reloaded model scores differently from training.
- **A registry step** (`Re-score the champion`, `Registry push`, `Set champion`; main only) printed `error: ...` and exited 2. On main these run with `--require-access`, so project 2 refusing the first call (no access) fails the step, where on a laptop the same call skips; a 401 or 403 after the first call answered fails it on every ref. The push also fails on main without `GITHUB_SHA` or without the registry digest of the image. The causes and fixes (a missing role, the Vertex AI service agent's grant, a push that failed after uploading, a promotion that failed partway, a champion that no longer loads) are in "Model registry (#111, ADR-006)" above. These steps run only on main: reproduce them from a laptop with the command in that section, never by adding the credentials flag to the chain in the README.

### Find the image a run pushed

Main runs only; a pull request builds the image but does not push it, and its `image_digest.txt` holds a local image ID. A run's image is the digest in its `image_digest.txt`. The tag `<git sha>` points to the newest push of that commit, so a dispatch or rerun on the same commit moves the tag to the new image and leaves the earlier one untagged; it is still there by digest.

```bash
D=$(mktemp -d); gh run download <run id> -D "$D"; cat "$D/model-artifacts/image_digest.txt"
gcloud artifacts docker images list us-east1-docker.pkg.dev/boston-resilience-twin-p2/brt-images/brt-train --include-tags
gcloud artifacts docker images describe <digest>        # <digest> is the whole line the first command prints
gcloud ai models list-version 586684011418484736 --region=us-east1 --project=boston-resilience-twin-p2   # the registry versions; 586684011418484736 is the id of `surge-forecast` in `gcloud ai models list`
```

The first prints the digest of that run's image. Run 43781040573 printed `...brt-train@sha256:b2eb79f21a21936fde9e6e191e63bc9d819f191dc0f628c8864e4d402365fa82`. The list has one row per image (`gcloud artifacts docker images list ... --format='value(version)' | wc -l` prints the count). The tag `d7001731c28802e4b33feaec0b77acb32a63375b` is on `sha256:b2eb79f21a21...`. `describe` on that digest prints `fully_qualified_digest` equal to the reference it was given. The fourth command prints one row per version of `surge-forecast`; version 4 is the one run 43781040573 registered. `gcloud ai models describe 586684011418484736@4 --region=us-east1 --project=boston-resilience-twin-p2` prints its `containerSpec.imageUri` ending in the same `@sha256:b2eb79f2...` and the labels `git_commit` `d7001731...` and `gate_decision` `keep_champion`. It had the alias `candidate` until the next push took it; `production` stays on version 1, which the gates kept (`@1` prints `default` and `production`). Aliases, rollback and `registry.py status` are in "Model registry (#111, ADR-006)" above.

The tag points to the newest push of that commit, so a dispatch or rerun moves it and leaves the earlier image untagged but reachable by its digest: of the two images built from `2afe4bc`, the tag is on the dispatch run 43560763834's `sha256:694b6bb02004...` and the first push, `sha256:2fb821823532...`, is untagged and still in the list. There is no cleanup policy yet, so every main run adds an image. `gcloud` needs a login with read access to project 2.

### A Slack alert did not arrive

The webhook is the repository secret `SLACK_ALERT_WEBHOOK`, read only by the last step, Notify Slack. No message is expected for a successful or cancelled pull request.

A repository admin sets the secret under Settings, Secrets and variables, Actions.

```bash
gh api repos/PritKalariya/boston-resilience-twin/actions/secrets --jq '.secrets[].name'   # names only; needs repo admin
gh api repos/PritKalariya/boston-resilience-twin/actions/jobs/$(gh run view <run id> --json jobs --jq '.jobs[]|select(.name=="Train, evaluate, gate")|.databaseId')/logs | sed 's/\x1b\[[0-9;]*m//g' | grep -E 'Slack|SLACK'
```

The first prints `SLACK_ALERT_WEBHOOK`. In the second, `Slack message sent: <kind>` means Slack took it (check the channel and the webhook's app). `::warning::SLACK_ALERT_WEBHOOK is empty (not set, or a fork PR)` means the secret is missing or the run is a fork's; the message it would have sent follows in the log. `is not an https URL` means the value is wrong, and `Slack post failed (<ExceptionType>)` is a Slack or network error; neither fails the run. To see the message for a finished run without sending it:

```bash
D=$(mktemp -d); gh run download 43781040573 -D "$D"
env -u SLACK_ALERT_WEBHOOK python3 Model-Development/scripts/steps/step_notify.py --artifacts "$D/model-artifacts" --repo PritKalariya/boston-resilience-twin --ref main --run-url https://github.com/PritKalariya/boston-resilience-twin/actions/runs/43781040573 --job-status success --main
```

It prints the warning and `Model pipeline: training complete` with the data version, `Decision: keep_champion`, `F1 margin: 0.2216` and `Worst-group recall gap: 0.0435` (run 43781040573). The same webhook serves the Airflow alerts ("Pipeline alerts (Slack)" above).

## Monitor workflow (#163)

`.github/workflows/monitor.yml` (ADR-037, decisions 4 and 5) runs each evening at 01:30 UTC, which is 20:30 in Boston through the winter: after the 18:05 evening run and the 20:00 missing-forecast check, on the same Boston date. It grades, checks drift, decides, and dispatches a retrain of `model.yml` when the decision says so. Its code is the `Monitoring/` component (`Monitoring/README.md`). It runs as `ci-writer` on main only (ADR-030), so it cannot run on a pull request. Until it runs on main, `Monitoring/tests/test_monitor_workflow.py` holds its shape and `Monitoring/tests/test_workflow_steps.py` runs the scripts of its download, runs-list and dispatch steps against a fake `gcloud` and `gh`.

**The steps.** Build the Monitoring image (before the Google auth, which writes a credentials file into the build context); authenticate as `ci-writer`; download `manifests/latest.json` and today's `monitoring/<date>.json`; grade, drift and decide (stubs until #169 and #170, which read the contract files and write nothing); download the decisions under `monitoring/decisions/`; list `model.yml`'s recent runs on main; plan the dispatch; dispatch; write the job summary; upload the plan as the artifact `monitor-plan`; post to Slack. A file not in the bucket yet is fine (gcloud says `matched no objects`, which the step logs and passes); any other gcloud error fails the step. The bucket holds no manifest, monitoring output or decision until #162, #169 and #170 write them, so until then every run is a quiet day.

**When it dispatches** (`Monitoring/src/monitoring/dispatch.py`, in this order):

1. A person's reason (the `retrain_reason` input) forces one retrain, whatever the decision, a run in progress or a cooldown says.
2. No decision file, or one dated another day than today (Boston): no dispatch. A stale `latest.json` is never acted on twice.
3. The decision says no retrain: no dispatch, and no Slack message.
4. This decision was already dispatched (a rerun of the same day): no dispatch, forced or not. A dispatched run is named `Model: retrain, decision <date>: <reasons>` (`model.yml`'s `run-name`), so the run list shows which decisions were dispatched. A run that succeeded, failed or has not finished counts; a cancelled one does not, since it never ran (a pending dispatch that a later push to main replaced), so that date is dispatched again. A name whose date does not parse is skipped.
5. Unless the decision is `forced`: a `model.yml` run on main in progress, or an earlier retrain's cooldown (the newest earlier dispatched decision's `cooldown_until` is after today), means no dispatch. A decision's own `cooldown_until` is the cooldown its retrain opens, so it never blocks itself.
6. Otherwise one dispatch, with `reason` (`decision <date>: <reasons>`) and `manifest` (`gs://boston-resilience-twin-data/manifests/<as_of>.json`, or empty before the first manifest).

`model.yml` records both inputs in its job summary ("Dispatched run") and in `artifacts/dispatch.json` (`reason`, `manifest`, `dispatched_by`), before any step that can fail. Training does not read the manifest yet; the rolling split will.

### Run it by hand

After the merge (`workflow_dispatch` works only from main):

```bash
gh workflow run monitor.yml --ref main -f dry_run=true                                   # the plan and the job summary only: no dispatch, no Slack
gh workflow run monitor.yml --ref main                                                   # the daily check, now
gh workflow run monitor.yml --ref main -f retrain_reason="new labels after the storm"    # force one retrain
gh run list --workflow monitor.yml --limit 5
```

A forced retrain runs `model.yml` on main: it pushes an image, registers a version and may move the champion, so use it deliberately. The reason is one line of at most 200 characters; it becomes `manual <date>: <reason>`.

### Read a run

The job summary says `retraining triggered` (or `would dispatch a retrain` on a dry run) with the reason, whether it was forced, the manifest and the model run's link, or `no dispatch` with why. The plan is in the artifact:

```bash
D=$(mktemp -d); gh run download <run id> -D "$D"; jq . "$D/monitor-plan/plan.json"
```

`why` gives the reason in words, for example `the decision says no retrain`, `a model.yml run is in progress (<url>): retry tomorrow, or force it with a reason` or `inside the cooldown of an earlier retrain until <date>`. `runs.json` beside it is the run list the plan read.

### Slack

The same repository secret as `model.yml`, `SLACK_ALERT_WEBHOOK` ("A Slack alert did not arrive" above). A dispatch posts `Retraining triggered` with the reason, the model run's link, whether it was forced, the manifest and the monitor run. A quiet day or a successful dry run posts nothing. A failed run posts `Monitor workflow failed at: <step>` and whether a retrain was dispatched before it. The dispatch step records the dispatch the moment `model.yml` is dispatched, so a failure after it (listing the runs, for example) still says `Retraining was triggered before the failure`, with `do not dispatch again` when the run's link was not found: do not force a second retrain. When the model run is not found within a minute of the dispatch, the message says `not found yet` and the run is still in the `model.yml` list under its name.

To see the messages without sending them, from the repo root (Python 3 only):

```bash
printf '%s' '{"dispatch": true, "forced": false, "reason": "decision 2026-12-03: fairness_gap", "manifest": ""}' > /tmp/plan.json
env -u SLACK_ALERT_WEBHOOK PYTHONPATH=Monitoring/src python3 -m monitoring.notify --plan /tmp/plan.json --job-status success --model-run-url https://github.com/PritKalariya/boston-resilience-twin/actions/runs/1 --monitor-run-url https://github.com/PritKalariya/boston-resilience-twin/actions/runs/2
```

It prints the warning `SLACK_ALERT_WEBHOOK is empty` and the message it would have sent, starting `Retraining triggered`.

### The plan on a laptop

The plan the workflow makes, on a local copy of the bucket layout (here D5's fixtures, which mirror it), in the image with no network:

```bash
docker build -f Monitoring/Dockerfile --target runtime -t brt-monitor:local .
B=$(mktemp -d); mkdir -p "$B/monitoring/decisions" "$B/manifests"; cp docs/contracts/fixtures/monitoring/decisions/2026-12-03.json "$B/monitoring/decisions/latest.json"; cp docs/contracts/fixtures/manifests/latest.json "$B/manifests/"; echo '[]' > "$B/runs.json"
docker run --rm --network none --user "$(id -u):$(id -g)" -v "$B:/data" brt-monitor:local python -m monitoring.dispatch --bucket /data --today 2026-12-03 --runs /data/runs.json --out /data/plan.json
```

The last prints `dispatch (decision 2026-12-03: fairness_gap): the decision says retrain` and writes the plan to `$B/plan.json` (`--user` lets it write there on Linux). With `--today 2026-12-04` it prints `no dispatch: the decision is for 2026-12-03, not today (2026-12-04): a stale decision is never acted on`. The command exits 2, naming the file, when a contract file does not match its schema or `latest.json` holds a `replay` decision.

### Access

`ci-writer` reads the data bucket through its `roles/storage.objectViewer` grant (#112) and gets `roles/storage.objectUser` conditioned to objects under `monitoring/` (`Deployment/terraform/iam.tf`, `ci_writer_monitoring`; #163, ADR-037 decision 8): `latest.json` and a rerun of the same date replace objects, which create alone cannot. Nothing writes there until #169 and #170. Prit applies it with the project 1 Terraform ("Project 1 infrastructure (Terraform)" below); the grant costs nothing. The job's GitHub token has `actions: write`, to list `model.yml`'s runs and dispatch it, and no other write.

## Versioned data (DVC)

The DVC remote is `gs://boston-resilience-twin-data/dvc` (`.dvc/config`), a
folder of its own in the data bucket, apart from the raw pulls under `raw/`.
Every team member and `airflow-vm-sa` hold `roles/storage.objectAdmin` on the
bucket (ADR-015), so all of them can pull and push. Storage is about $0.02
per GB a month; noncurrent versions are deleted after 30 days (#48).

DVC reads Google Application Default Credentials, not the `gcloud` login.
On a laptop, log in once:

```bash
gcloud auth application-default login
```

On `airflow-vm` the attached service account is picked up with no login.

### Stages (#18, ADR-024)

`Data-Pipeline/dvc.yaml` holds one stage per `daily_pipeline` step of the full
build (the legacy parse once per year), from the downloads to
`processed/labels.parquet` and `processed/features.parquet`. Each stage runs
`python scripts/pipeline_steps.py <step>`, the same `run_step` the DAG task
calls, so a missing input or key stops it with the DAG's message. Left out: the
two live NWS snapshot tasks (nothing rebuilds past snapshots, and no stage
reads them) and the schedule state in `Data-Pipeline/data/state/`.

On the host (a laptop, or the checkout on airflow-vm), run DVC from `Data-Pipeline/`; `.dvc/` stays at the repo root. Inside the Airflow containers `Data-Pipeline/` is its own bind mount (ADR-029), so DVC runs from `/opt/airflow/repo` there, as `push_data` does ("In Airflow" below):

```bash
cd Data-Pipeline
dvc pull        # team members: the data dvc.lock names
dvc repro       # "Data and pipelines are up to date." after a pull; otherwise runs what changed
dvc status      # which stages changed, without running them
dvc dag         # the stages and their order
```

Without remote access, `dvc repro` rebuilds every stage from the public
sources (about 2 GB of downloads). It needs Python 3.12 with
`Data-Pipeline/requirements.txt`, `NOAA_CDO_TOKEN` in the environment
(`docs/data-access.md`) and `BRT_AS_OF`, the as-of date every stage reads
(ADR-039): `export BRT_AS_OF=$(TZ=America/New_York date +%F)`. A stage that
runs without it stops; a `dvc repro` that runs nothing does not need it. Stages run one after the other, with no retries: a
clean clone took 630 s on a laptop (2026-10-27), 389 s of it the seven downloads, and a
second `dvc repro` 12 s. The data and the DVC cache take about 2.1 GB each.

**Changing a step.** `dvc.yaml` is generated from `pipeline_steps.step_plan`;
do not edit it. After changing `step_plan`, a script's imports or the steps
in `dvc_stages.STEPS`, run:

```bash
python Data-Pipeline/scripts/dvc_stages.py           # rewrite Data-Pipeline/dvc.yaml
python Data-Pipeline/scripts/dvc_stages.py --check   # exit 1 while it is stale (a test checks this too)
```

### Data versions (#40)

A data version is a commit that changes `Data-Pipeline/dvc.lock`, with the
files it names pushed to the remote. The versions so far:

| commit | from | what changed |
|---|---|---|
| `a86e6e5` | #18, the first full build (2026-10-27) | everything, from the public sources |
| `0812b8b` | #94, a rebuild after rebasing onto #18 (2026-10-27) | newer weather, alert and static downloads, so `features.parquet` changed; the 311 parquet files were rewritten with the same rows; `daily_counts` and `labels.parquet` are identical |

**Making one.** From `Data-Pipeline/`, after new public data (the 2026 legacy
311 file and the new-system export refresh daily). `dvc repro` alone does not
download it: the download stages depend only on their code and config, and the
as-of date is not a dependency (ADR-039), so with nothing new on disk DVC
prints `Stage 'ingest_legacy_311' didn't change, skipping`. Fetch first, with
the version's as-of date, then rebuild:

```bash
export BRT_AS_OF=$(TZ=America/New_York date +%F)   # one date for every step and stage (ADR-039)
for s in ingest_legacy_311 ingest_new_311 ingest_noaa_logan ingest_tides ingest_open_meteo ingest_alert_history; do
  python scripts/pipeline_steps.py $s                # replaces a file only when its content changed
done
dvc status                                 # the download stages show "changed outs"
dvc repro                                  # reruns them and everything after; dvc.lock changes
python scripts/dvc_push.py                 # push first, so the commit never points at missing data
git add dvc.lock && git commit
```

A full `daily_pipeline` DAG run fetches the same files and can replace the two
download commands (Srikar, #99).

Do not force the download stages (`dvc repro -f ingest_...`) to make a version.
Without the schedule state in `Data-Pipeline/data/state/`, they download every
year again, and Open-Meteo and the IEM alert files come back with a few bytes
changed (response metadata), so `dvc.lock` changes while `features.parquet`
stays byte-identical. That is noise, not a version. Checked 2026-10-27.

The DAG writes the same files but does not update `dvc.lock`, so a DAG run is
not a version until someone runs the steps above. That holds on airflow-vm
too: a run there does not create a data version.

**Listing and comparing.**

```bash
git log --oneline -- dvc.lock     # every version, newest first
dvc diff a86e6e5 HEAD             # outputs added, deleted or modified between two versions
dvc diff                          # the workspace against HEAD's dvc.lock
```

`dvc diff` reads folder listings from the cache, so run `dvc pull` (or
`dvc fetch`) for both versions first if it reports missing cache.

**Checking out a previous version.** Only the data, keeping today's code:

```bash
git checkout <older> -- dvc.lock
dvc pull                          # or dvc checkout, when the cache has it
dvc status                        # "Data and pipelines are up to date." for that version
```

Back to the current version:

```bash
git checkout HEAD -- dvc.lock
dvc pull
```

With today's code and an older `dvc.lock`, `dvc status` may list stages whose
code changed since; that is expected. For code and data from the same commit,
check out the whole commit (`git checkout <older>`, then `dvc pull`) and return
with `git checkout main` and `dvc pull`.

- **`ERROR: '.../dvc.yaml' does not exist`.** DVC was run from the repo
  root. Run it from `Data-Pipeline/`.
- **`ingest_noaa_logan cannot start: NOAA_CDO_TOKEN not set`.** Export the
  token (team members: the runbook's "API keys in .env" fills `.env`; DVC does
  not read `.env`, so `set -a && . ../.env && set +a` first).
- **A stage you did not change reruns.** Its code changed: every stage depends
  on `pipeline_steps.py` and on the scripts it runs.
- **`ingest_static_layers` stops with `... could not be read as a vector
  layer`.** The open data portal (ArcGIS Hub) sent a short reply instead of the
  file; it happened once in a fresh rebuild (Prit, #97). Delete that file in
  `Data-Pipeline/data/raw/static/` and run `dvc repro` again. A check and retry
  in `static_layers.py` itself is later work for its owner.

Check the remote from the repo root:

```bash
dvc remote list     # gcs  gs://boston-resilience-twin-data/dvc  (default)
dvc status -c       # compares the local cache with the remote; fails without access
dvc pull            # fetch the data the current commit points to
```

Push through the helper, not bare `dvc push`, in anything automated:

```bash
python Data-Pipeline/scripts/dvc_push.py
```

It skips the push, logs one line and exits 0 when there is no access:
`dvc push skipped: no Google credentials ...` when no credentials are found,
or `dvc push skipped: these credentials have no access ...` when the bucket
refuses them (a grader's own Google account), followed by DVC's own error
line. Any other failure, such as a full disk, a network error or a push that
runs past 30 minutes, fails the run.

**In Airflow** the last task of `daily_pipeline`, `push_data`, runs the same
helper. DVC refuses to run outside a git repository, so `docker-compose.yaml`
mounts `.git` (read-only), `.dvc` and `.dvcignore` at `/opt/airflow/repo`, and
`Data-Pipeline/dvc.yaml` and `dvc.lock` (read-only, #18), so the push sends the
outputs the committed `dvc.lock` names that are in the local cache. A DAG run
adds nothing to that cache, so on airflow-vm, which has none, `push_data`
uploads nothing and logs `Everything is up to date.`
After pulling a change to those mounts, run `docker compose down`, then
`docker compose up -d --build --wait`. DVC is in the Airflow image (ADR-022),
so a change to its pins in `Data-Pipeline/requirements.txt` also needs that
rebuild. To run only the push task:

```bash
docker compose exec airflow-scheduler airflow tasks test daily_pipeline push_data
```

Inside the containers there are no Google credentials on a laptop, so it logs
`dvc push skipped: no Google credentials ...` and succeeds. On `airflow-vm`
the service account is picked up. To try a real push from a laptop, pass your
login into a one-off container:

```bash
docker compose run --rm \
  -v ~/.config/gcloud/application_default_credentials.json:/tmp/adc.json:ro \
  -e GOOGLE_APPLICATION_CREDENTIALS=/tmp/adc.json \
  airflow-scheduler airflow tasks test daily_pipeline push_data
```

- **`push_data` fails with `/opt/airflow/repo is not a git repository`.** The
  containers were started before the DVC mounts. Run `docker compose down`,
  then `docker compose up -d --build --wait`.
- **`dvc pull` fails with `Anonymous caller does not have storage.objects.get`.**
  No Application Default Credentials. Run the login above.
- **`does not have storage.objects.get` with your email.** Your account lacks
  bucket access. Ask the project 1 owner to check `team_members` in tfvars.
- **`UserWarning: ... without a quota project`** or the login's warning that it
  cannot add `boston-resilience-twin` as the quota project. Harmless: Cloud
  Storage does not need a quota project.
- **`dvc: command not found`, or `No module named dvc` from `dvc_push.py`.** Run
  `pip install -r Data-Pipeline/requirements.txt` in the Python 3.12 venv. In
  Airflow, rebuild the image (above).

## Schema and statistics (every run)

`schema_stats.py` describes the processed tables on every run (#35): for each table, the schema (columns, types, share missing) and summary statistics (numeric spread, category shares, rows per year). In `daily_counts`, where every unit and group has the same number of rows, the category shares are shares of requests, so a storm group's share of the counts is tracked.

```bash
python Data-Pipeline/scripts/schema_stats.py            # located and daily_counts, into Data-Pipeline/data/processed/stats/
python Data-Pipeline/scripts/schema_stats.py --no-docs  # skip the Great Expectations data docs
```

Outputs in `Data-Pipeline/data/processed/stats/` (versioned with the rest of `Data-Pipeline/data/` by DVC):

- `<table>.json`: the schema and statistics. Replaced each run, so the previous run's numbers are the version before it.
- `drift.json`: shifts from the previous run beyond the thresholds in `Data-Pipeline/config/stats_thresholds.csv`, plus every schema change (a column added, removed or retyped).
- `data_docs/index.html`: Great Expectations data docs showing the same numbers. Open it in a browser.

The run compares with the previous run's files before replacing them, and builds the data docs before it writes any JSON, so a failed run leaves the previous files as they were. If the statistics, the thresholds and the data docs are all unchanged it writes nothing, so a rerun on the same data leaves the folder as it was. `drift.json` keeps the statistics it compared against (`baselines`), so after a threshold change a rerun on the same data checks that same comparison again with the new values. Shifts are printed and saved but do not fail the run; the validation steps (#17) are what stop a run. To change a threshold, edit the config in a reviewed PR. A table that does not exist yet (`daily_counts` before #15 merges) is skipped and reported.

## Project 1 infrastructure (Terraform)

Config lives in `Deployment/terraform/`. It covers project 1 only (ADR-009):
the Airflow VM, the data bucket, the VM service account, the empty secret
slots (three API keys, five Airflow secrets and the Slack webhook), the
project 1 APIs, and IAM. Nothing for Cloud Run, Artifact Registry,
Vertex, or Gemini.

State is in the GCS bucket `boston-resilience-twin-tfstate` under the prefix
`project1`. That bucket is not managed by Terraform.

The data bucket `boston-resilience-twin-data` has object versioning on, so an
overwritten raw pull is kept as a noncurrent version. A lifecycle rule deletes
noncurrent versions 30 days after they become noncurrent, which bounds the cost
of keeping every overwrite. Live objects are never deleted by the rule, so a
mistaken overwrite can still be rolled back inside that 30-day window. Confirm
the rule on the bucket with:

```bash
gcloud storage buckets describe gs://boston-resilience-twin-data \
  --format="default(lifecycle_config)"
```

### Cost before you apply

| Resource | Running | Stopped or idle |
|---|---|---|
| `airflow-vm` (e2-medium, us-east1) | about $24.46 a month | $0 of compute |
| 30 GB pd-balanced boot disk | about $3 a month | about $3 a month, billed even when the VM is stopped |
| Ephemeral external IPv4 | about $3.65 a month ($0.005/hour) | $0, released when the VM stops |
| `boston-resilience-twin-data` bucket | storage charged per GB stored | same |
| Service account, secret slots, IAM, API enablement | $0 | $0 |
| **Total** | **about $31.11 a month** | **about $3 a month** |

Budget is $50 of credits per member and is not pooled. The VM runs 24/7 only
for the live run and for tests, and is stopped otherwise (ADR-029).

### Apply

One time, if not already done:

```bash
gcloud auth application-default login
gcloud config set project boston-resilience-twin
```

Then:

```bash
cd Deployment/terraform
cp terraform.tfvars.example terraform.tfvars   # fill in the real addresses
terraform init
terraform plan -var-file=terraform.tfvars -out=tfplan
terraform apply tfplan
```

`terraform.tfvars` and `tfplan` are gitignored. Never commit either.

Run `terraform plan` once more after the apply. A clean plan ("No changes")
is the check that the config matches what is actually in the project.

### Adding a secret value

Terraform creates the secret slots empty. Values are added by hand and never
go into a `.tf` file, a tfvars file, chat, the repo, or a ticket.

Who can: the members listed in the `secret_writers` tfvars variable. They hold
`roles/secretmanager.secretVersionAdder` on the three API key slots
(`local.secret_ids`) and on `slack-alert-webhook` (`local.slack_secret_ids`) in
`Deployment/terraform/secrets.tf`, and on nothing else. That is the permission
to add a new version. It is not project wide and it does not let them read the
values back. Every team member reads the three API keys
(`roles/secretmanager.secretAccessor`); `slack-alert-webhook` and the five
`airflow-*` slots are read by `airflow-vm-sa` only, which also holds
`roles/secretmanager.viewer` on the four optional slots (the three API keys and
the webhook) so the boot render can tell "no version" from a failed read. Writers hold no grant on the
five `airflow-*` slots, so the project owner adds those ("Secrets on the VM").

```bash
read -rs VALUE && printf '%s' "$VALUE" | gcloud secrets versions add <secret> --data-file=-; unset VALUE
```

Run it, paste the value at the blank prompt, and press Enter. `read -s` hides
the paste, and `printf '%s'` sends it without a trailing newline. gcloud stores
stdin byte for byte, so a trailing newline would become part of the key and the
NOAA and Census APIs would reject it. The value never appears in shell history,
and `unset` clears it from the shell even if the gcloud call fails.

To confirm a stored value has no trailing newline (prints its last character):

```bash
gcloud secrets versions access latest --secret=<secret> | tail -c 1 | od -An -c
```

If it prints `\n`, add a new version with the command above and disable the
old one. If a value is ever exposed, add a new version with a fresh value and
disable the old version.

### Stop the VM when idle

```bash
gcloud compute instances stop airflow-vm --zone=us-east1-b
```

Start it again with:

```bash
gcloud compute instances start airflow-vm --zone=us-east1-b
```

The external IP is ephemeral, so the VM gets a different address after every
start. Look it up with:

```bash
gcloud compute instances describe airflow-vm --zone=us-east1-b \
  --format='get(networkInterfaces[0].accessConfigs[0].natIP)'
```

SSH goes through OS Login:

```bash
gcloud compute ssh airflow-vm --zone=us-east1-b
```

Two IAM facts make that work, both of them in Terraform: every team member has
`roles/compute.osLogin`, and every team member has
`roles/iam.serviceAccountUser` on `airflow-vm-sa` alone. The second one is
needed because the VM has a service account attached, and logging in to such a
VM counts as acting as that service account. The grant is scoped to the one
service account, not the project.

A grant to a member who has never signed in to GCP fails with
"User ... does not exist". Each member signs in once, then `terraform apply` is
re-run to pick up the grants that failed.

A stopped VM still plans clean: the config ignores the attributes that move on
their own (the ephemeral IP, the resolved boot image, OS Login SSH keys).

### Sudo on the VM

`roles/compute.osLogin`, which every team member has, is SSH without sudo.
Sudo is `roles/compute.osAdminLogin`, and it is held only by the members
listed in the `vm_admins` tfvars variable (the owner and Srikar). The grant is
on the `airflow-vm` instance, not on the project, so it does not follow to any
other VM that project 1 gains later.

Check whether you have it by running any root command over SSH:

```bash
gcloud compute ssh airflow-vm --zone=us-east1-b --command='sudo -n true && echo sudo ok'
```

To give someone sudo, add their `user:` address to `vm_admins` in
`terraform.tfvars` (one line) and apply:

```bash
cd Deployment/terraform
terraform plan -var-file=terraform.tfvars -out=tfplan
terraform apply tfplan
```

Removing the line and applying again takes it away. A member who has never
signed in to GCP fails the same way as the other IAM grants above.

### Tear down

The data bucket has `force_destroy = false`, so a destroy fails while objects
are still in it. Empty it first, deliberately, only when the data is no longer
needed. The 30-day lifecycle rule clears old versions, not live ones, so this
step is still required:

```bash
gcloud storage rm -r --all-versions gs://boston-resilience-twin-data/**
```

Then destroy all Project 1 resources:

```bash
cd Deployment/terraform
terraform destroy -var-file=terraform.tfvars
```

**The state bucket is not destroyed by Terraform.** `boston-resilience-twin-tfstate`
is outside this config on purpose, so a destroy cannot delete the state it is
reading. Remove it by hand, last, after the destroy has finished:

```bash
gcloud storage rm -r --all-versions gs://boston-resilience-twin-tfstate
```

## Project 2 infrastructure (Terraform)

Config lives in `Deployment/terraform-project2/` (#105, ADR-030). It covers project 2 only
(`boston-resilience-twin-p2`, ADR-009): its APIs, the Docker repository `brt-images`, the model
bucket `boston-resilience-twin-p2-models`, the Workload Identity pool and provider for GitHub
Actions, the service accounts `ci-reader` and `ci-writer` with their grants, the custom role
`modelRegistrar`, the $50 budget and teammate access. It shares nothing with project 1's
config: its own state, its own variables. What each resource is for is in
`Model-Development/README.md`, "Project 2 infrastructure". Every command below was run on main
(`b9d69ce`) on 2026-11-14, except `apply`, the bootstrap and the teardown, which are human only.

State is in the GCS bucket `boston-resilience-twin-p2-tfstate` under the prefix `project2`, in
project 2. That bucket, the project and its billing link were created by hand once (ADR-030,
"Bootstrap"), before the first `terraform init`, and Terraform never manages them.

Calls with your own login bill a quota project. gcloud's default project is project 1, where
the Billing Budgets call is refused (`USER_PROJECT_DENIED`), so pass
`--project=boston-resilience-twin-p2` or `--billing-project=boston-resilience-twin-p2` as below.
The Terraform config sets its own (`versions.tf`).

### Cost before you apply

| Resource | Running | Idle |
|---|---|---|
| APIs, the Workload Identity pool and provider, both service accounts, the custom role, IAM grants, the budget | $0 | $0 |
| Vertex AI Model Registry (model versions and aliases) | $0: no endpoint is created (endpoints bill by the hour) | $0 |
| `brt-images` (Artifact Registry: $0.10 per GB a month after 0.5 GB free, [pricing](https://cloud.google.com/artifact-registry/pricing)) | about $0.41 a month at 4,622 MB (18 images, as of main run 43792327977, 2026-11-16) | same; every main run adds an image, about 0.25 GB compressed (10 images were 2,075 MB on 2026-11-14), so about $0.025 a month more per run |
| `boston-resilience-twin-p2-models` (Cloud Storage Standard, us-east1: $0.020 per GB a month, [pricing](https://cloud.google.com/storage/pricing)) | cents: a version's files are under 1 MB (about 200 KB for XGBoost) | same |
| **Total** | **about $0.42 a month as of main run 43792327977, growing with main runs** | **same** |

There is no cleanup policy on `brt-images` yet, so this total has no ceiling: it grows by about
$0.025 a month with each main run and never shrinks (ADR-032 consequences): 100 more main runs
add about $2.50 a month. Check the size with
`gcloud artifacts repositories describe brt-images --location=us-east1 --project=boston-resilience-twin-p2`
(`Repository Size`). Budget is $50 of credits per member and is not pooled; project 2 runs on the
owner's credits.

### Apply (human only)

Never run by Claude Code. One time, if not already done:

```bash
gcloud auth application-default login
```

Then:

```bash
cd Deployment/terraform-project2
cp terraform.tfvars.example terraform.tfvars   # the billing account (gcloud billing accounts list) and project_admins
terraform init
terraform fmt -check && terraform validate     # prints "Success! The configuration is valid."
terraform plan -var-file=terraform.tfvars -out=project2.tfplan
terraform apply project2.tfplan
rm project2.tfplan
```

`terraform.tfvars` and `project2.tfplan` are gitignored (`*.tfvars`, `*.tfplan`; `git check-ignore -v
project2.tfplan` names the rule). Never commit either: both hold the billing account id, the plan
file in the budget resource. A plan prints that id in the budget's resource id, so do not paste plan output
into an issue or PR without removing it.

Run `terraform plan -var-file=terraform.tfvars` once more after the apply. On main it prints
`No changes. Your infrastructure matches the configuration.`, the check that the config matches
the project.

A grant to a teammate in `project_admins` who has never signed in to Google Cloud fails with
"User ... does not exist", as in project 1: they sign in once, then the apply is run again.

### Read the outputs

```bash
cd Deployment/terraform-project2 && terraform output
```

Six values: `ci_reader_email`, `ci_writer_email`, `image_repository`
(`us-east1-docker.pkg.dev/boston-resilience-twin-p2/brt-images`), `model_bucket`, `project_number`
(`570429679915`) and `workload_identity_provider`
(`projects/570429679915/locations/global/workloadIdentityPools/github/providers/github-oidc`).
They are public identifiers: `.github/workflows/model.yml` writes the provider and both emails in its
two auth steps. If one changes (a recreated pool or account), change `model.yml` in the same PR.

### Check the CI identities

```bash
P=boston-resilience-twin-p2
gcloud iam workload-identity-pools providers describe github-oidc --project=$P --location=global \
  --workload-identity-pool=github --format='value(state,attributeCondition)'
for sa in ci-reader ci-writer; do
  gcloud iam service-accounts keys list --iam-account=$sa@$P.iam.gserviceaccount.com --managed-by=user --format='value(name)' | wc -l
  gcloud iam service-accounts get-iam-policy $sa@$P.iam.gserviceaccount.com --format='value(bindings.members)'
done
gcloud iam roles describe modelRegistrar --project=$P --format='value(includedPermissions)'
gcloud artifacts repositories get-iam-policy brt-images --location=us-east1 --project=$P \
  --format='table(bindings.role,bindings.members)'
```

On main the first prints `ACTIVE` and
`assertion.repository_id == '1404951557' && assertion.repository_owner_id == '71484962'`. Each
account lists `0` user-managed keys; `ci-reader` is bound on `.../attribute.repository_id/1404951557`
(any run of the repository) and `ci-writer` on `.../attribute.ref/refs/heads/main` (main only). The
role prints
`aiplatform.models.get;aiplatform.models.list;aiplatform.models.update;aiplatform.models.upload;aiplatform.operations.list`.
The repository policy (run on 2026-11-15) lists `roles/artifactregistry.reader` for
`service-570429679915@gcp-sa-aiplatform.iam.gserviceaccount.com`, the Vertex AI service agent (#153),
and `roles/artifactregistry.writer` for `ci-writer`. A key in either list is a leak: delete it (`gcloud iam service-accounts keys delete`) and tell the
team. The organization also enforces `iam.disableServiceAccountKeyCreation`, so a new key cannot be
made.

Project 1's read grant for both accounts on `boston-resilience-twin-data` is in project 1's config
(`Deployment/terraform/iam.tf`, `ci_data_bucket_reader`) and only a project 1 admin can read the
bucket policy; a model workflow run whose "Pull the training data (DVC)" step passes shows it works.

### A failed auth step in the model workflow

The steps "Authenticate to Google Cloud (ci-reader)" and "(ci-writer)" in `model.yml` exchange the
run's OIDC token through the provider above.

- **A fork pull request** has no OIDC token and fails here by design. A maintainer reruns it from a
  branch of this repository.
- **`ci-writer` outside main**: `model.yml` uses it only when `MAIN_RUN` is true. Any other ref is
  refused by the `refs/heads/main` binding when the auth step asks for a token. Do not widen the binding: pull requests must not push images or register models.
- **Both refused on main**: the repository was recreated or moved, so its numeric ids no longer
  match the provider's condition or `ci-reader`'s binding. Update `github_repository_id` and
  `github_repository_owner_id` in `variables.tf`
  (`gh api repos/PritKalariya/boston-resilience-twin -q '.id, .owner.id'`) and apply. A rename alone
  changes nothing.
- **Auth passes, a later call is refused** (403 on the image push, the model bucket or Vertex AI): a
  grant in `iam.tf` is missing or was changed by hand. Compare with the plan; never fix it with a
  broader role in the console.
- **Upload refused with 400, naming the Vertex AI Service Agent and `brt-images`**: the agent's
  `artifactregistry.reader` grant is missing, not a `ci-writer` role. See "Model registry (#111,
  ADR-006)" above.

### Budget alerts

The budget emails at 25, 50 and 80 percent of $50 spent before credits, and when the month's
forecast crosses 80 percent. It has no notification channel, so the recipients are Google's
default: the Billing Account Administrators and Billing Account Users of the billing account, which
is the project 2 owner. Teammates in `project_admins` hold project roles only and get no alert; to
alert someone else, add a monitoring notification channel to `budget.tf` in a reviewed PR.

The budget lives on the billing account, not in the project. Reading it needs a billing account
role, `roles/billing.viewer` or above (the owner has it); a project role such as `roles/editor`
is refused. To check it is there, without printing the billing account id:

```bash
cd Deployment/terraform-project2
BA=$(awk -F'"' '/^billing_account/{print $2}' terraform.tfvars)
gcloud billing budgets list --billing-account="$BA" --billing-project=boston-resilience-twin-p2 \
  --format='table(displayName,amount.specifiedAmount.units,budgetFilter.creditTypesTreatment,thresholdRules.len())'
unset BA
```

It prints `boston-resilience-twin-p2 credit`, `50`, `EXCLUDE_ALL_CREDITS` and `4`. An alert at 50
percent or more means something is running that should not be: an endpoint, or `brt-images` grown
large. Look in the project's billing report by service.

`terraform destroy` removes the budget. Deleting the project alone does not: the budget stays on the
billing account, filtered on a project that no longer exists, until it is deleted there
(`gcloud billing budgets delete`, with the same billing role) or by a destroy run first.

### Tear down (human only)

The model bucket has `force_destroy = false`, so a destroy fails while it holds files. Empty it
first, deliberately, only when no registered version is needed (every version's files are there,
and a rollback needs them):

```bash
gcloud storage rm -r --all-versions gs://boston-resilience-twin-p2-models/**
```

Then destroy the project 2 resources:

```bash
cd Deployment/terraform-project2
terraform destroy -var-file=terraform.tfvars
```

A destroy cannot simply be undone by applying again: Google keeps deleted Workload Identity pools,
providers and custom roles for a while, their ids cannot be reused meanwhile, and an apply in that
window fails with "already exists".

- **The pool `github` and the provider `github-oidc`**: held for 30 days, and can be undeleted all that
  time. Undelete and import them:

  ```bash
  P=boston-resilience-twin-p2
  gcloud iam workload-identity-pools undelete github --location=global --project=$P
  gcloud iam workload-identity-pools providers undelete github-oidc --workload-identity-pool=github --location=global --project=$P
  terraform import -var-file=terraform.tfvars google_iam_workload_identity_pool.github projects/$P/locations/global/workloadIdentityPools/github
  terraform import -var-file=terraform.tfvars google_iam_workload_identity_pool_provider.github projects/$P/locations/global/workloadIdentityPools/github/providers/github-oidc
  ```

- **The custom role `modelRegistrar`**, by days since the destroy:
  - **Days 1 to 7**: undelete and import it:

    ```bash
    P=boston-resilience-twin-p2
    gcloud iam roles undelete modelRegistrar --project=$P
    terraform import -var-file=terraform.tfvars google_project_iam_custom_role.model_registrar projects/$P/roles/modelRegistrar
    ```

  - **Days 8 to 37**: it is pending permanent deletion. `gcloud iam roles undelete` fails and the id
    cannot be reused. Wait, or change `role_id` in `iam.tf` (for example `modelRegistrar2`) in a
    reviewed PR and apply.
  - **After day 37**: the id is free; apply normally.

Then plan, and apply what remains. A deleted project's id can never be reused, so after `gcloud projects delete`
below, project 2 cannot come back under the name `boston-resilience-twin-p2`: a new project means a
new id, new tfvars and new identifiers in `model.yml`.

The APIs stay enabled (`disable_on_destroy = false`), and the Vertex AI model versions are data, not
Terraform resources: delete them in Vertex AI first if they must go. The state bucket
`boston-resilience-twin-p2-tfstate`, the billing link and the project are outside Terraform. Remove
them by hand, last (ADR-030):

```bash
gcloud storage rm -r --all-versions gs://boston-resilience-twin-p2-tfstate
gcloud projects delete boston-resilience-twin-p2
```

## Airflow on the VM

How Airflow runs on `airflow-vm`, and why: ADR-016, with the boot provisioning and the checkout owner in ADR-029. The VM runs the same `docker-compose.yaml` as the local stack, checked out from `main` at `/opt/boston-resilience-twin` and owned by the host user `airflow` (UID 50000). Run docker commands on the VM with `sudo` and git commands as `sudo -u airflow`. Nobody joins the `docker` group: it is root-equivalent, and `sudo` keeps the operator list equal to ADR-018's. The VM's `.env` is mode 600 and owned by UID 50000, so only that user and root can read it. `sudo docker compose` runs as root and reads it; `docker compose` without `sudo` cannot, so every compose command in this runbook uses `sudo`, and the file's mode is never loosened.

The VM runs 24/7 only for the live run and for tests, and is stopped otherwise (ADR-029). Days it was stopped are caught up by the next full build (the DAG's default range): every download refetches what is new and every later step rebuilds from 2015. A date range writes a slice to data/slices/ and does not backfill. After a stop, run one full build with no `-c` ("Run the data pipeline DAG" above): `sudo docker compose exec airflow-scheduler airflow dags trigger daily_pipeline`.

### First-time setup (new or rebuilt VM only)

The VM's startup script (`Deployment/terraform/startup.sh`, set as the `startup-script` metadata key) installs Docker Engine and the compose plugin, creates the `airflow` user, clones `main` into `/opt/boston-resilience-twin`, installs the code-sync timer ("Update after a merge to main") and, last, renders `.env` from Secret Manager ("Secrets on the VM"). It runs on every boot and does nothing for a part that is already done. It does not start the stack.

1. Add the five `airflow-*` values to Secret Manager first ("Secrets on the VM", "Generating and adding values"). Without them the script stops at the `.env` step and the stack has no `.env`. Compose would then start on the dev defaults (`airflow`/`airflow`), which is why step 3 refuses to start without one.

2. After `terraform apply`, check the startup log and the code-sync timer. Every log line starts with `brt-startup:`, the `.env` line says `rendered /opt/boston-resilience-twin/.env: 10 keys`, and the last line is `brt-startup: done`. A failed timer install only logs `warning: brt-code-sync.timer is not installed`, so also check that `list-timers` shows a NEXT time, not `n/a` or `0 timers listed`. The VM's clock is UTC, so 17:00 Boston shows as `22:00:00 UTC` (`21:00:00 UTC` while daylight saving time is on):

   ```bash
   sudo journalctl -u google-startup-scripts.service --no-pager | grep brt-startup
   systemctl list-timers brt-code-sync.timer
   ```

   The script waits up to 10 minutes for apt's lock, because automatic updates hold it on first boot. A line starting `brt-startup: error:` names the problem (for a secret, its name, never its value); fix it, then rerun the script (step 4).

3. Start the stack. The command refuses to start without a non-empty `.env` (root checks it, since the file is mode 600), so a failed render cannot leave the stack running on the dev defaults:

   ```bash
   cd /opt/boston-resilience-twin && { sudo test -s .env || { echo ".env is missing or empty: not starting. Read the startup log (step 2), fix the cause, rerun the script (step 4)." >&2; false; }; } && sudo docker compose up -d --build --wait
   ```

   The first start takes about 10 minutes on an e2-medium, half of it pulling the Airflow image. It is not hung.

4. To rerun the startup script without a reboot (it renders `.env` again):

   ```bash
   sudo google_metadata_script_runner startup
   ```

   Editing `startup.sh` is an in-place Terraform update that takes effect at the next boot or with this command. A changed `.env` reaches the containers only when they are recreated: run the closing commands under "Rotation" instead of the bare command, so the stack is recreated only if `.env` was rewritten.

To update after a merge to `main`, see "Update after a merge to main" below.

The script itself never pulls (the code-sync timer it installs does, "Update after a merge to main"), never changes ownership of an existing checkout, and exits with an error rather than touch a `/opt/boston-resilience-twin` that is not a git repository. A VM made before #60 has a root-owned checkout: replace it with `terraform apply -replace=google_compute_instance.airflow` instead of repairing it by hand. The `vm_admins` sudo grants are recreated in the same apply. DVC inside a container works only from the repo root (`/opt/airflow/repo`): from inside `Data-Pipeline/` it reports "not inside of a DVC repository", because that directory is a mount point.

### Secrets on the VM (#64, ADR-034)

airflow-vm does not run on the compose dev defaults. Its Airflow and Postgres secrets, the API keys and the Slack webhook are Secret Manager secrets in project 1. The startup script reads them as `airflow-vm-sa` and renders `/opt/boston-resilience-twin/.env` on every boot. Laptops are unchanged: they keep the dev defaults and their own `.env`.

| Secret | `.env` variable | If it has no version |
|---|---|---|
| `airflow-postgres-password` | `POSTGRES_PASSWORD` | required: boot render stops |
| `airflow-admin-password` | `_AIRFLOW_WWW_USER_PASSWORD` | required |
| `airflow-jwt-secret` | `AIRFLOW__API_AUTH__JWT_SECRET` | required |
| `airflow-api-secret-key` | `AIRFLOW__API__SECRET_KEY` | required |
| `airflow-fernet-key` | `FERNET_KEY` | required |
| `noaa-cdo-token` | `NOAA_CDO_TOKEN` | optional: written empty, warning logged |
| `census-api-key` | `CENSUS_API_KEY` | optional |
| `nws-user-agent` | `NWS_USER_AGENT` | optional |
| `slack-alert-webhook` | `SLACK_ALERT_WEBHOOK` | optional |

`.env` also holds `AIRFLOW_UID=50000`, the owner of the checkout (50000, not `id -u`, which is 0 under `sudo`).

**How the render works.**

- It fetches every secret first with `gcloud secrets versions access latest` (project named explicitly, trailing newlines stripped). Only then does it write.
- If a required secret cannot be read, is empty, or has a value that cannot be written safely (a single quote or line break; for the Postgres password anything but letters and digits, because it sits in a connection URL; for the Fernet key anything but one or more comma-separated 44-character keys), the existing `.env` is not touched, the log names the secret (never its value) and the script exits non-zero, so there is no `brt-startup: done`.
- A missing version on an optional secret writes `NAME=''` and logs `warning: optional secret <name> has no version`. "No version" means the read failed and `gcloud secrets versions list <name> --filter=state=ENABLED --limit=1` succeeded with no output (`airflow-vm-sa` holds `roles/secretmanager.viewer` on the four optional slots for this). A task that needs the key fails naming it (`credentials.require`). Any other failure to read an optional secret, including a failed listing or a slot that does not exist yet, stops the render like a required one, so a network blip never blanks a key.
- It writes a temp file in the same directory under `umask 077`, sets owner `50000:50000` and mode 600, and renames it over `.env`. `.env` is never edited in place.
- It never starts or restarts compose. Containers read `.env` only when they are created, so after any change run `sudo docker compose up -d --wait`.

Rerun without a reboot: `sudo google_metadata_script_runner startup`, then recreate with `cd /opt/boston-resilience-twin && sudo docker compose up -d --wait` only if `.env`'s inode changed. The closing commands under "Rotation" run both and make that check.

**Generating and adding values** (the project owner, from a laptop signed in with `gcloud auth login`; writers hold no grant on these five slots). Each value goes straight into `gcloud` and is never shown. The passwords and the JWT and API keys are hex only, because the Postgres password sits inside a connection URL:

```bash
P=boston-resilience-twin
openssl rand -hex 24 | tr -d '\n' | gcloud secrets versions add airflow-admin-password --project=$P --data-file=-
openssl rand -hex 24 | tr -d '\n' | gcloud secrets versions add airflow-postgres-password --project=$P --data-file=-
openssl rand -hex 32 | tr -d '\n' | gcloud secrets versions add airflow-jwt-secret --project=$P --data-file=-
openssl rand -hex 32 | tr -d '\n' | gcloud secrets versions add airflow-api-secret-key --project=$P --data-file=-
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())" | tr -d '\n' | gcloud secrets versions add airflow-fernet-key --project=$P --data-file=-
```

The `python` line needs `cryptography` (the repo venv has it). Without it, use the Airflow image: replace `python -c ...` with `docker compose run --rm -T --no-deps airflow-scheduler python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` and `tr -d '\r\n'`. Do not run the Postgres line on a VM that already has data until the migration says to ("One-time migration"): the password inside the running database must change first.

**One-time migration of the existing VM** (keeps run history; no fresh volume). Do these in order. Terraform has been applied from `main` (slots, grants, the new startup script) and all five values exist.

1. The VM is running on its old `.env`. Pause the DAGs and make sure no run is active. Between step 2 and step 4 the containers cannot open new database connections, so a run in flight would fail:

   ```bash
   cd /opt/boston-resilience-twin
   sudo docker compose exec -T airflow-scheduler airflow dags list
   sudo docker compose exec -T airflow-scheduler airflow dags pause <dag_id>          # each DAG
   sudo docker compose exec -T airflow-scheduler airflow dags list-runs <dag_id> --state running
   ```

   `list-runs` must print nothing for every DAG (also check `--state queued`).

2. Change the database user's password to the new secret. The password goes through stdin only (`printf` is a shell builtin, so it is not in any process's command line), and nothing runs if it is empty or not letters and digits (`ALTER USER ... PASSWORD ''` would remove the password):

   ```bash
   pw=$(gcloud secrets versions access latest --secret=airflow-postgres-password --project=boston-resilience-twin) &&
   case "$pw" in ''|*[!A-Za-z0-9]*) echo "airflow-postgres-password is empty or not letters and digits; stopping" >&2; false;; esac &&
   printf "ALTER USER airflow PASSWORD '%s';\n" "$pw" | sudo docker compose exec -T postgres psql -U airflow -d airflow -v ON_ERROR_STOP=1; unset pw
   ```

   It prints `ALTER ROLE`. `gcloud` on the VM runs as `airflow-vm-sa`, which reads the slot.

3. Render the new `.env`. Record the inode first, so step 4 can tell whether the render wrote a new file:

   ```bash
   before="$(sudo stat -c %i .env 2>/dev/null || echo none)"
   sudo google_metadata_script_runner startup
   ```

   The script's output ends with `rendered ... 10 keys`.

4. Recreate the containers only if `.env` was rewritten (its inode changed from `$before`); otherwise stop and read the startup output above (the closing commands under "Rotation" do steps 3 and 4 together):

   ```bash
   after="$(sudo stat -c %i .env 2>/dev/null || echo none)"
   if [ "$after" != "$before" ]; then
     sudo docker compose up -d --wait
   else
     echo ".env was not rewritten: not recreating. Read the startup output above." >&2
   fi
   ```

   Run steps 3 and 4 in the same shell session, since `$before` lives only there.

5. Reset the admin password. The compose file uses the FAB auth manager (`AIRFLOW__CORE__AUTH_MANAGER` is `FabAuthManager`), whose user lives in the metadata database and keeps its first password: `_AIRFLOW_WWW_USER_PASSWORD` only matters when the user is first created. `users reset-password` without `--password` asks for it with `getpass`, which reads two lines from stdin when there is no terminal (`-T`). Never pass the value with `--password`: that is a command-line argument. The CLI prints a harmless `Password input may be echoed` warning:

   ```bash
   pw=$(gcloud secrets versions access latest --secret=airflow-admin-password --project=boston-resilience-twin) && [ -n "$pw" ] &&
   printf '%s\n%s\n' "$pw" "$pw" | sudo docker compose exec -T airflow-scheduler airflow users reset-password --username airflow; unset pw
   ```

   It prints `User "airflow" password reset successfully`.

6. Encrypt what the database already stores with the new Fernet key. `rotate-fernet-key` only re-encrypts rows already marked encrypted, so a variable or connection saved while the key was empty (the dev defaults) stays plain text. Nothing is stored today, but check instead of assuming:

   ```bash
   sudo docker compose exec -T airflow-scheduler airflow rotate-fernet-key
   sudo docker compose exec -T postgres psql -U airflow -d airflow -At -c "select (select count(*) from variable where val is not null and is_encrypted is not true) || '|' || (select count(*) from connection where (password is not null and is_encrypted is not true) or (extra is not null and is_extra_encrypted is not true));"
   ```

   The query prints counts only, never a value: variables, then connections. Expect `0|0`. If it prints anything else, re-save the affected variables and connections so the new key encrypts them: export and import them again inside the container, with `umask 077`, the files in the container's `/tmp`, deleted as soon as the command ends (the trap runs even if a step fails). The files hold plain-text values for that short time:

   ```bash
   sudo docker compose exec -T airflow-scheduler bash -c '
     umask 077
     trap "rm -f /tmp/brt-variables.json /tmp/brt-connections.json" EXIT
     airflow variables export /tmp/brt-variables.json &&
     airflow variables import -a overwrite /tmp/brt-variables.json &&
     airflow connections export /tmp/brt-connections.json --file-format json &&
     airflow connections import --overwrite /tmp/brt-connections.json'
   ```

   Run the count query again; it must print `0|0`.

7. Unpause the DAGs you paused, then run the checks below.

**Checks** (print no secret):

```bash
# airflow/airflow must now fail: 401 (it was 201 on the dev defaults)
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8080/auth/token -H 'Content-Type: application/json' -d '{"username":"airflow","password":"airflow"}'
# the Fernet key is set: more than 40 characters (45 for one key, 90 while a rotation holds two)
sudo docker compose exec -T airflow-scheduler airflow config get-value core fernet_key | wc -c
# .env is mode 600, owned by airflow
sudo stat -c '%a %U' /opt/boston-resilience-twin/.env
```

**Rotation.** Every rotation ends with the closing commands, because containers read `.env` only when they are recreated. They record `.env`'s inode, rerun the startup script, read the inode again, and recreate the stack only if it changed. A successful render writes a temp file and renames it over `.env`, so the inode changes every time; a failed render leaves the old file, with the same inode (or `none`, on a VM with no `.env`, where recreating would start the stack on the dev defaults). The check is on the file, not on a log line, because a manual run from an SSH session may not log under `google-startup-scripts.service`:

```bash
cd /opt/boston-resilience-twin
before="$(sudo stat -c %i .env 2>/dev/null || echo none)"
sudo google_metadata_script_runner startup
after="$(sudo stat -c %i .env 2>/dev/null || echo none)"
if [ "$after" != "$before" ]; then
  sudo docker compose up -d --wait
else
  echo ".env was not rewritten (inode $before): stack not recreated. Read the startup script's output above, or the boot log: sudo journalctl -u google-startup-scripts.service --no-pager | grep brt-startup" >&2
fi
```

Then destroy the old version: disabled versions still bill, and a destroyed one cannot be read again, so check the stack first. List the versions with `gcloud secrets versions list <secret> --project=boston-resilience-twin` and run `gcloud secrets versions destroy <number> --secret=<secret> --project=boston-resilience-twin`. A leaked value is rotated the same way.

- **`airflow-postgres-password`** (DAGs paused and no active run, as in the migration step 1): add the new version first, then change the password in the database from that version, then recreate. The value is never held only in a shell variable: it is in Secret Manager before anything uses it, so a failed step is repeated from the secret.
  1. From the laptop, add the new version. `.env` does not change until the render reruns, so nothing breaks yet:

     ```bash
     openssl rand -hex 24 | tr -d '\n' | gcloud secrets versions add airflow-postgres-password --project=boston-resilience-twin --data-file=-
     ```

  2. On the VM, read it back and run `ALTER USER`: the command from migration step 2, unchanged (it refuses an empty value or one that is not letters and digits, and the password goes through stdin only).
  3. The closing commands. Until they run, the containers still hold connections made with the old password. If step 2 fails, do not run them: fix the cause and repeat step 2, which reads the same version.
  4. Destroy the old version (the closing paragraph).

- **`airflow-jwt-secret`** and **`airflow-api-secret-key`**: only with no active DAG run (the JWT secret signs the tokens running tasks use, the API secret key signs UI sessions; people log in again afterwards). Add a new version with `openssl rand -hex 32 | tr -d '\n' | gcloud secrets versions add <secret> --project=boston-resilience-twin --data-file=-`, then the closing commands.
- **`airflow-fernet-key`**: in four steps, so nothing stored is ever unreadable.
  1. Add `new,old` as the version (the first key encrypts, any listed key decrypts):

     ```bash
     old=$(gcloud secrets versions access latest --secret=airflow-fernet-key --project=boston-resilience-twin)
     new=$(python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
     printf '%s,%s' "$new" "$old" | gcloud secrets versions add airflow-fernet-key --project=boston-resilience-twin --data-file=-
     ```

  2. The closing commands (this recreates the containers with both keys).
  3. On the VM: `sudo docker compose exec -T airflow-scheduler airflow rotate-fernet-key`.
  4. Add `new` alone: `printf '%s' "$new" | gcloud secrets versions add airflow-fernet-key --project=boston-resilience-twin --data-file=-; unset old new`, then the closing commands again. Destroy both older versions (the old key alone and `new,old`). If the laptop shell was closed since step 1, `new` is gone from the shell; recover it from the latest version, which is still `new,old` (do this before adding the new version): `new=$(gcloud secrets versions access latest --secret=airflow-fernet-key --project=boston-resilience-twin | cut -d, -f1)`.
- **`airflow-admin-password`**: add a new version (`openssl rand -hex 24 | tr -d '\n' | gcloud secrets versions add airflow-admin-password --project=boston-resilience-twin --data-file=-`), run the reset command from migration step 5 on the VM, then the closing commands (they keep `.env` equal to the secret; the admin user itself only changes through the reset command).

**Test the render on a laptop** (no root, no Docker, no cloud call): `Deployment/terraform/README.md` ("Testing the .env render") shows the stub that drives it.

### After a VM start

Nothing to do. The services use `restart: unless-stopped`, so Docker brings them back at boot, and the stack is healthy about 1 minute after the VM starts. Check with:

```bash
cd /opt/boston-resilience-twin && sudo docker compose ps
```

All four services (postgres, airflow-apiserver, airflow-scheduler, airflow-dag-processor) should show `(healthy)`.

**Stop the VM, never the containers.** Running `docker compose stop` or `down` before a VM stop marks the containers as stopped by hand, and they stay down after the next start. If that happens, run `sudo docker compose up -d --build --wait`.

**A start after 17:00 runs that evening on old code.** The code-sync timer ("Update after a merge to main") runs at 17:00 Boston and does not catch up at boot. A VM started after 17:00 runs that evening's 18:05 run on the code it last pulled. To sync first, start the service by hand; it waits if a run is already in progress:

```bash
sudo systemctl start brt-code-sync.service
```

### Open the UI (laptop)

The API server listens on the VM's `127.0.0.1:8080` only, and no firewall rule opens 8080. Open a tunnel and leave its terminal running:

```bash
gcloud compute ssh airflow-vm --zone=us-east1-b -- -N -L 18080:localhost:8080
```

Then browse to `http://localhost:18080` and log in as `airflow` with the password in the Secret Manager secret `airflow-admin-password` (ADR-034). Read it on the VM, where `gcloud` runs as `airflow-vm-sa`: `gcloud secrets versions access latest --secret=airflow-admin-password --project=boston-resilience-twin`. Team members hold no grant on that slot, but this is not limited to people with sudo: any process on the VM, container tasks included, can get `airflow-vm-sa`'s token from the metadata server and read the slot. That adds no new exposure, since those processes can already read every slot `airflow-vm-sa` can, and the same values are in `.env`. Port 18080 avoids your local stack's 8080. Ctrl+C closes the tunnel. Health without a browser: `curl -s http://localhost:18080/api/v2/monitor/health`.

### Update after a merge to main

The VM updates itself at 17:00 Boston, so every step ends before the 18:05 evening run (ADR-040):
- **The timer.** `brt-code-sync.timer`, which the startup script installs, runs `Data-Pipeline/scripts/code_sync.py` with `python3 -B`.
- **What it does.** It pulls `main` and rebuilds the stack only when one of the inputs listed below changed. Every failure alerts, in the journal and, once the webhook secret has a version, in Slack.
- **It never changes code under a run.** While a `daily_pipeline` run is queued or in progress, it waits for the next 17:00.
- **A build never stops a run.** It builds the image before it recreates the containers.
- **A rebuild that waited or failed is retried.** It records the commit the stack was last built from (`/var/lib/brt-code-sync/built`), so that rebuild is tried again, and alerted again, at every 17:00 until it goes through.
- **With no record, it rebuilds everything.** On the first sync, or with a lost or damaged record, it rebuilds and recreates every container, Postgres included, since nothing says what the image was built from. If the record cannot be written (a full disk), the alert says so, and every 17:00 does this again until it can.
- **A rebuild by hand is picked up as a cached one** at the next 17:00.

Check the timer (its NEXT time is in UTC) and the last run, or run it now instead of waiting:

```bash
systemctl list-timers brt-code-sync.timer
sudo journalctl -u brt-code-sync.service -n 20 --no-pager
sudo systemctl start brt-code-sync.service
```

By hand, the same two steps. **Unlike the timer, they do not wait for a run, and they swap the code under one.** First check that both of these print `No data found`:

```bash
cd /opt/boston-resilience-twin && sudo docker compose exec airflow-scheduler airflow dags list-runs daily_pipeline --state running
cd /opt/boston-resilience-twin && sudo docker compose exec airflow-scheduler airflow dags list-runs daily_pipeline --state queued
```

```bash
sudo -u airflow git -C /opt/boston-resilience-twin pull --ff-only
cd /opt/boston-resilience-twin && sudo docker compose up -d --build --wait
```

`Data-Pipeline/` is mounted as a directory (ADR-029), so the containers see the pulled files at once.

The second line is needed only when one of these changed (the rebuild triggers code_sync.py uses):
- `docker-compose.yaml`;
- `airflow.Dockerfile` or `airflow.Dockerfile.dockerignore`;
- a file the Dockerfile copies (today `Data-Pipeline/requirements.txt`), or any `requirements*` file;
- `.dvcignore`. It is still a single-file mount, and `up -d` keeps a container whose settings did not change, so after a `.dvcignore` change add `--force-recreate`.

The rebuild reads the `.env` the startup script rendered. The VM runs `main` only. Test branches on your laptop.

### Run a DAG from the CLI

```bash
cd /opt/boston-resilience-twin
sudo docker compose exec airflow-scheduler airflow dags unpause <dag_id>
sudo docker compose exec airflow-scheduler airflow dags trigger <dag_id>
sudo docker compose exec airflow-scheduler airflow dags list-runs <dag_id>
```

New DAGs start paused (`DAGS_ARE_PAUSED_AT_CREATION`), and a run triggered on a paused DAG stays `queued`.

A full build of `daily_pipeline` on a fresh airflow-vm (e2-medium, empty `Data-Pipeline/data/`, `main` at `1a46550`, started 2026-11-07 01:59 UTC) takes about 34 minutes: 4.5 to download everything (1.7 GB of 311 files), 7 for `validate_raw`, 5.5 for the 12 legacy years, 2 for merging, combining, `spatial_join` and `daily_counts`, 7 for labels, features and `validate_processed`, 7.5 for statistics and bias slicing, and under 1 for `push_data`. A second full build right after takes about 26 minutes, since the downloads skip what is settled, and writes byte-identical outputs to `interim/` and `processed/` (#39). Memory is tightest while `schema_and_statistics` and `bias_slicing` run together: 42 MB available at the low point of the first build, with no task killed.

These times predate #107. A first build now also fetches the 1,134 alert bulletins ("Alert history" above), about 20 minutes by that estimate, not yet timed on the VM. The downloads run side by side before `validate_raw`, so `ingest_alert_history` becomes the longest of them, and a first build should take about 15 minutes more, roughly 50 in all. A second build fetches only new bulletins, so its time should not change.

### Troubleshooting

- **Triggerer shows red in the UI's health panel.** Expected: the stack has no triggerer service (ADR-016).
- **SSH stalls after "Server accepts key".** Your laptop's ssh-agent has the key but it is locked. Run `ssh-add ~/.ssh/google_compute_engine` on the laptop, then retry.
- **A task is OOM-killed or the scheduler restarts.** With the stack idle, the VM has about 2.5 GB free and no swap. Check `sudo docker inspect -f '{{.Name}} restarts={{.RestartCount}} oom={{.State.OOMKilled}}' $(sudo docker compose ps -aq)` and `free -m`.
- **`gcloud compute ssh` offers to create an SSH key.** You ran it on the VM itself. The prompt shows where you are: `@airflow-vm` is the VM.

### Memory budget on airflow-vm

The budget and its reasons: ADR-031 (it amends ADR-016's parallelism note by reference). Measured in run `mem-baseline-20261110` on airflow-vm (e2-medium, us-east1-b) at main `e200b8c`: a full build from 2026-11-10 01:59:37 to 02:25:16 UTC (25 min 39 s).

**The budget.** Limits are set per service in `docker-compose.yaml`, so laptops get them too:

| Service | Setting |
|---|---|
| airflow-scheduler | `mem_limit: 2560m` (tasks run here) |
| airflow-dag-processor | `mem_limit: 640m` |
| airflow-apiserver | `mem_limit: 512m` |
| airflow-init | `mem_limit: 768m` |
| postgres | no limit; `oom_score_adj: -500`, so the kernel kills a task before the database |

`AIRFLOW__CORE__PARALLELISM` stays 4. Four tasks share the one-slot pool `heavy_memory`: `ingest_alert_history`, `ingest_static_layers`, `schema_and_statistics` and `bias_slicing` (the constant `HEAVY_MEMORY_TASKS` in `daily_pipeline.py`). `airflow-init` creates the pool on every start (`airflow pools set` updates an existing pool). With the pool, run 2 took 25 min 00 s, 39 s faster than the baseline, because the heavy tasks no longer contend.

If the pool does not exist, the scheduler does not run the tasks that name it: it logs `Tasks using non-existent pool 'heavy_memory' will not be scheduled` (Airflow 3.3.2, `jobs/scheduler_job_runner.py`, line 788), and the run waits without failing. Fix: `docker compose run --rm airflow-init`.

Baseline lows, before the pool and the limits (MiB available, 3908 MiB host, no swap):

| Stage | Low |
|---|---|
| ingest, 4 downloads in parallel | 509 |
| validate_raw | 1807 |
| legacy parse, 4-wide | 1074 |
| merge, combine, join, counts | 623 (combine_311) |
| labels and features | 1726 |
| validate_processed | 723 |
| schema_and_statistics and bias_slicing overlapping (before the pool) | 81 |
| bias_slicing alone | 1514 |
| push_data | 2211 |

Container peaks before the limits (`memory.peak`, includes page cache): scheduler 2805 MiB, dag-processor 446, apiserver 380, postgres 89. With the limits in place, the scheduler's `memory.peak` reads about its limit once page cache fills, so judge it by the anonymous peak. With the pool and the limits (run `mem-20261110`, `ba08086`, 2026-11-10): host low 463 MiB (485 MB) for about 3 s during `combine_311` alone, 15 MB short of the 500 MB target and accepted (ADR-031); scheduler anonymous peak 2219 MiB; `oom_kill 0` in every container; 1.58 s stalled for memory. The `combine_311` window varies by about 160 MiB between runs (623 MiB in the baseline).

**When to re-measure.** A service or DAG joins the VM, a task becomes heavy (it needs about 1 GiB or more), or a check below fails. A new heavy task also joins the pool and its constant.

**Pass rule.** All of these:

- a host low of at least 450 MiB available (the target is 500 MB; run 2 measured 463 MiB, accepted short of target in ADR-031)
- the scheduler's anonymous peak below its 2560m limit (flag it if it is within 250 MiB)
- `oom_kill 0` in every container
- the scheduler's `memory.pressure` full total under 10 s for the build

A single low under 450 MiB is re-run once before it counts, because the `combine_311` window varied by about 160 MiB between runs.

`docker inspect`'s `OOMKilled` reports only a container's main process. A task killed inside the scheduler shows up only as `oom_kill` in the scheduler's `memory.events`.

**How to re-measure.** On the VM, from `/opt/boston-resilience-twin`. Start from freshly created containers, so `memory.peak`, `memory.events` and `memory.pressure` cover this build only:

```bash
sudo docker compose up -d --force-recreate --wait
```

Start the sampler. Every 1 s it logs host available memory and the scheduler's anonymous memory, plus the top processes when available memory is low. Every ~5 s it logs each container. Times are UTC.

```bash
cat > /tmp/memsample.sh <<'EOF'
#!/bin/bash
S=/sys/fs/cgroup/system.slice/docker-$(docker inspect -f '{{.Id}}' boston-resilience-twin-airflow-scheduler-1).scope
( while true; do
    a=$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo)
    n=$(awk '/^anon / {print int($2/1048576)}' "$S/memory.stat")
    echo "$(date -u +%T) avail=$a sched_anon=$n"
    if [ "$a" -lt 1500 ]; then
      echo "$(date -u +%T) top $(ps -eo rss=,args= --sort=-rss | head -5 | awk '{printf "%dMiB:%s | ", $1/1024, substr($0, index($0,$2), 60)}')"
    fi
    sleep 1
  done ) &
while true; do
  echo "$(date -u +%T) $(docker stats --no-stream --format '{{.Name}}={{.MemUsage}}' \
    | sed -e 's/boston-resilience-twin-//' -e 's/-1=/=/' -e 's| / .*||' | tr '\n' ' ')"
  sleep 3
done
EOF
chmod +x /tmp/memsample.sh
sudo nohup /tmp/memsample.sh > /tmp/mem.log 2>&1 &
```

Trigger a full build:

```bash
sudo docker compose exec -T airflow-scheduler airflow dags unpause daily_pipeline
sudo docker compose exec -T airflow-scheduler airflow dags trigger daily_pipeline -r mem-<yyyymmdd>
```

When every task shows success: stop the sampler, keep its log, then read the host low, the scheduler's anonymous peak, each container's counters, and the task timeline that pins which tasks were running at the low:

```bash
sudo pkill -f memsample.sh
cp /tmp/mem.log ~/                  # /tmp is cleared on every boot
grep -o '^[0-9:]* avail=[0-9]*' ~/mem.log | sort -t= -k2 -n | head -5
grep -o 'sched_anon=[0-9]*' ~/mem.log | cut -d= -f2 | sort -n | tail -1
for c in $(sudo docker compose ps -q); do
  s=/sys/fs/cgroup/system.slice/docker-$(sudo docker inspect -f '{{.Id}}' $c).scope
  echo "$(sudo docker inspect -f '{{.Name}}' $c) peak=$(( $(cat $s/memory.peak) / 1048576 ))MiB $(grep -E '^(max|oom_kill) ' $s/memory.events | tr '\n' ' ')stall_full_us=$(awk '/^full/ {sub("total=","",$5); print $5}' $s/memory.pressure)"
done
sudo docker compose exec -T airflow-scheduler airflow tasks states-for-dag-run daily_pipeline mem-<yyyymmdd> \
  | awk -F'|' 'NR>2 && $4 ~ /[a-z]/ {gsub(/ /,"",$3); gsub(/ /,"",$5); gsub(/ /,"",$6); gsub(/ /,"",$7); print substr($5,12,8), substr($6,12,8), $3, $7}' | sort
```

`memory.peak` resets when a container restarts, so read it before any restart (`docker compose up`, `down` or a VM stop). Stop the VM afterwards (ADR-029):

```bash
gcloud compute instances stop airflow-vm --zone=us-east1-b
```

## 311 ingestion (issue #6)

Code: `Data-Pipeline/scripts/ingest_311.py`. Schedule: `Data-Pipeline/config/ingest_311_sources.csv`. In Airflow it is two tasks of `daily_pipeline` (Run the data pipeline DAG above): `ingest_legacy_311` runs the script with `--system legacy`, then `ingest_new_311` with `--system new_system`. They run one after the other because both write the same schedule state.

### What a run does
For each source, in order:
1. Not due: skip, no request.
2. Due: read the Analyze Boston catalog entry. If change detection is `catalog` and the hash, size, and last-modified time are unchanged, skip.
3. Otherwise download to a temporary file, check it (not empty, the columns its parser reads, at least one record), and only then replace the current file. A download identical to the current file leaves the file untouched. A failed check keeps the current file, logs the source as `failed`, and leaves it due for the next run.

| Files | Every | Change detection |
|---|---|---|
| 2015.csv to 2024.csv | 30 days | catalog |
| 2025.csv | 7 days | catalog |
| 2026.csv | 1 day | catalog |
| new_system.csv | 1 day | none (catalog size is stale), always downloaded when due |

The script writes these local folders only (all gitignored) and never uploads anything; raw data reaches Cloud Storage only through DVC (see Versioning to Cloud Storage below).
- `Data-Pipeline/data/raw/311/`: the downloads only, byte for byte: `<year>.csv` and `new_system.csv`. `legacy_311.py` and `new_311.py` read these. A run with nothing new leaves the folder exactly as it was.
- `Data-Pipeline/data/state/311/_manifest.json`: schedule state, catalog fingerprints, sha256, row counts. A manifest written before the direct upload was removed may still hold an `uploaded` section; it is ignored.
- `Data-Pipeline/data/state/311/_runs.jsonl`: one line per run: every file's action (`downloaded`, `updated`, `skipped`, `failed`), reason, rows, previous rows, malformed rows.
- `Data-Pipeline/data/interim/new_system_as_published.parquet`: new-system records as text, timestamps untouched (they end in `+00` but are Boston local time; see ADR-020), plus `source_system = new`, the label `map_311.py` uses. Written when `new_system.csv` changed or the parquet is missing or is not the one last written. In the DAG it goes to the run's folder, so a slice writes its own.

The first run downloads everything: about 1.7 GB of legacy files plus about 25 MB for the new system.

### Run by hand
From the repo root:
```
python Data-Pipeline/scripts/ingest_311.py --dry-run
python Data-Pipeline/scripts/ingest_311.py
python Data-Pipeline/scripts/ingest_311.py --system legacy
python Data-Pipeline/scripts/ingest_311.py --only legacy_2024 --force
```
`--dry-run` asks the catalog about the due sources and writes nothing. `--system` limits a run to one system, as the DAG tasks do. `--force` ignores the schedule for the selected sources. Exit code 1 means at least one file failed; the current files were kept.

### Move files from the old layout (once)
Before the #6 review the script kept its state and the parquet inside `raw/311/`. If your `Data-Pipeline/data/raw/311/` has `_manifest.json`, `_runs.jsonl` or a `prepared/` folder, run these from the repo root before the first run of this version:
```
mkdir -p Data-Pipeline/data/state/311
mv -n Data-Pipeline/data/raw/311/_manifest.json Data-Pipeline/data/state/311/
mv -n Data-Pipeline/data/raw/311/_runs.jsonl Data-Pipeline/data/state/311/
rm Data-Pipeline/data/raw/311/prepared/new_system.parquet
rmdir Data-Pipeline/data/raw/311/prepared
ls -a Data-Pipeline/data/raw/311 Data-Pipeline/data/state/311
```
- The downloads stay where they are, and the moved manifest keeps their schedule, so nothing is downloaded again.
- `mv -n` never overwrites a file that is already there. `rmdir` removes only an empty folder.
- The old `prepared/new_system.parquet` is derived data with the old label (`new_system`). The next run writes `Data-Pipeline/data/interim/new_system_as_published.parquet` from `new_system.csv`, with `new`.
- `ls -a` should show only the CSV files in `raw/311/`, and `_manifest.json` and `_runs.jsonl` in `state/311/`.
- Until you move them, the script reads the old `raw/311/_manifest.json` without changing it and logs a warning, so a run still downloads only what is due. That run writes `state/311/_manifest.json`, so `mv -n` then leaves the old files in place: delete the old `raw/311/_manifest.json` (it is out of date) and keep the old log next to the new one with `mv -n Data-Pipeline/data/raw/311/_runs.jsonl Data-Pipeline/data/state/311/_runs_before_move.jsonl`.

### Versioning to Cloud Storage
There is no direct upload: issue #6 requires raw data to reach GCS only through DVC. Each file in `raw/311/` is a persist out of the `ingest_legacy_311` or `ingest_new_311` stage in `Data-Pipeline/dvc.yaml` (#18), so it is versioned and pushed with the rest of the data ("Versioned data (DVC)"). `raw/311/` holds only the downloads and changes only when a source changed, so DVC sees a new version only then.

`gs://boston-resilience-twin-data/raw/311/` still holds 1,739,455,041 bytes from an earlier direct upload by this script, outside DVC. The team decides whether to keep or delete them; do not delete them before that.

### Airflow environment
The tasks run like every `daily_pipeline` task: `docker-compose.yaml` mounts `Data-Pipeline/data` writable at `/opt/airflow/repo/Data-Pipeline/data`, so a task writes the same folders as a run by hand, and `pipeline_steps.py` passes every path. Like every `ingest_*` task they retry twice (about 5 to 10, then 10 to 15 minutes). A failed source makes the script exit with code 1, which fails the task; a missing `ingest_311_sources.csv` fails at once without retrying. `max_active_runs` is 1 and the two tasks run one after the other, so two runs never write the same files. Unlike other steps, the 311 ingest tasks do not delete their outputs before they run (`keep_outputs` in `pipeline_steps.py`): their outputs are the downloads.

### When something goes wrong
- A source shows `failed`: read its `reason` in the task log or `Data-Pipeline/data/state/311/_runs.jsonl`. The old file is still in place. Fix the cause, then clear the task or wait for the next run.
- `_manifest.json is not valid JSON`: fix it by hand, or delete it. Deleting makes the next run download every file again; files whose content did not change are kept as they are.
- The log says `no schedule state in ... yet; reading .../raw/311/_manifest.json`: the state is still in the old place. See Move files from the old layout.
- 403 `SignatureDoesNotMatch` from S3: the redirect handler in `ingest_311.py` strips the `:443` that Analyze Boston writes into its S3 links. If this comes back, check that `CkanClient` still uses `StripDefaultPortRedirect`.

### Each January
Add a row for the new year (for example `legacy_2027`) with its resource id from `https://data.boston.gov/api/3/action/package_show?id=311-service-requests`, `refresh_days` 1. Change the previous year to 7 and the one before it to 30. Change it by PR, like any config.
